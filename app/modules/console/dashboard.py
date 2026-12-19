"""Agent 可观测性 Dashboard（FastAPI）。"""
from __future__ import annotations

from app.core.paths import app_root
import argparse
import hashlib
import threading
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from app.core.network.local_http import local_request_error


log = logging.getLogger(__name__)
_CONFIG_WRITE_LOCK = threading.RLock()

#: 记忆神经网络里最多画多少个节点（前端 JS 的 MAX_NODES 用这个值填进去）
MEM_NET_MAX_NODES = 220

# companion_log.txt 的增量解析缓存（只增不减的文件，按已读位置增量解析）
_COMPANION_LOG_CACHE = {
    "offset": 0,        # 已解析到的位置（文本模式的 tell cookie）
    "pending": "",      # 上次没读完的半行
    "decisions": [],
    "outcomes": [],
}


_HTML_PAGE = (Path(__file__).parent / "static" / "dashboard.html").read_text(encoding="utf-8")


def _read_companion_log(log_path: Path) -> tuple[list, list]:
    """读 companion_log.txt（只增不减），**只解析新增的部分**。

    原来每次请求都把整个文件读进来逐行 json.loads —— 文件 2.87 MB / 12,872 行时
    实测 69.5 ms/次，而前端每 5 秒轮询一次，代价随文件增长线性恶化。
    这里记下已解析到的位置，只解析新追加的行（末尾半行留到下次）。
    """
    cache = _COMPANION_LOG_CACHE
    try:
        size = log_path.stat().st_size
    except OSError:
        return [], []
    if size < cache["offset"]:
        # 文件被截断 / 轮转 → 全量重来
        cache["offset"] = 0
        cache["pending"] = ""
        cache["decisions"] = []
        cache["outcomes"] = []
    if size > cache["offset"]:
        try:
            with log_path.open("r", encoding="utf-8") as f:
                f.seek(cache["offset"])
                chunk = f.read()
                cache["offset"] = f.tell()
        except OSError:
            return cache["decisions"], cache["outcomes"]
        text = cache["pending"] + chunk
        lines = text.split("\n")
        cache["pending"] = lines.pop()      # 最后一段可能是半行，留到下次
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if rec.get("kind") == "outcome":
                cache["outcomes"].append(rec)
            elif "decision" in rec and "kind" not in rec:
                cache["decisions"].append(rec)
    return cache["decisions"], cache["outcomes"]


# --------------------------------------------------------------------------
# 项目总览面板：数据源读取层
#
# 面板是**文件观测器**：独立子进程，只读磁盘上的文件，不去碰运行中的进程。
# 跨进程统计通过已落盘的台账读取。
#
# 这一层负责：路径解析 + 读文件 + 聚合。端点只负责拼装。
# 硬约束：任何数据源缺失/为空/损坏，端点都必须返回 200 + 空结构，不许 500。
# --------------------------------------------------------------------------

# dashboard.py 自己所在仓库（app/modules/console/dashboard.py -> 上两级）。
# 工具注册表与对账脚本永远以"代码所在仓库"为准，跟面板的工作目录无关。
_REPO_ROOT = app_root()

# 工具清单/对账结果比较重（要真的建一遍注册表），缓存 60s。
_TOOLS_TTL = 60.0
_tools_cache: dict = {}

# 本项目实际调的是 MiniMax **国产平台**（https://api.minimaxi.com/v1），
# 账单按**元**结算 —— 所以面板的成本 Tab 一律用人民币口径。
# 美元表（DEFAULT_PRICE_TABLE，国际站）留在 app/agents/llm/model_prices.py 里做对照，
# 面板**不混币种**：一个总数里只可能出现一种货币。

# 占位价目表（每百万 token，**人民币**）—— 只在 app/agents/llm/model_prices.py
# 拿不到时兜底（那时金额一律标 estimated=true，并把用到的单价原样吐出来，
# 方便人纠正）。数字取自国产平台 MiniMax-M3 标准档官方价。


def _project_root() -> Path:
    """配置文件所在仓库根：优先当前工作目录，回落到 dashboard.py 所在仓库。"""
    cwd = Path.cwd()
    if (cwd / "config.yaml").is_file():
        return cwd
    if (_REPO_ROOT / "config.yaml").is_file():
        return _REPO_ROOT
    return cwd


def _resolve_data_dir(trace_db) -> Path:
    """data/ 目录：优先跟着 trace db 走（面板就是被 --trace-db 指到 data/ 的）。"""
    parent = Path(trace_db).parent
    if str(parent) not in ("", "."):
        return parent
    return Path("data")


def _yaml_load(path: Path) -> dict:
    """读 yaml，坏文件/缺文件一律当空 dict（面板不许因为配置坏了就 500）。"""
    try:
        import yaml
    except ImportError:
        return {}
    try:
        raw = path.read_text("utf-8-sig")
    except OSError:
        return {}
    try:
        data = yaml.safe_load(raw)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _secret_values(root: Path) -> set:
    """配置里的敏感串（API key 等）—— 给所有响应做兜底脱敏。

    API key 绝不能出现在任何响应体里：
    这里把 config.yaml 里所有 *_api_key 的值收集起来，
    中间件逐个替换掉（即使某个端点不小心写进去了也拦得住）。
    """
    out = set()
    raw = _yaml_load(root / "config.yaml")

    def _walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if isinstance(v, str) and re.search(r"(^|_)(api_key|password|secret|token)$", str(k), re.I):
                    v = v.strip()
                    if v:
                        out.add(v)
                else:
                    _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(raw)
    _walk(dict(os.environ))
    try:
        _walk(json.loads((root / "settings.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return out


async def _redacted_chunks(chunks, secrets):
    """跨分块替换敏感串，只暂存可能组成敏感串的末尾。"""
    secrets = sorted((secret.encode("utf-8") for secret in secrets),
                     key=len, reverse=True)
    pending = b""
    async for chunk in chunks:
        pending += chunk.encode("utf-8") if isinstance(chunk, str) else chunk
        while pending:
            overlap = 0
            for secret in secrets:
                for length in range(min(len(secret) - 1, len(pending)), overlap, -1):
                    if pending.endswith(secret[:length]):
                        overlap = length
                        break
            safe_length = len(pending) - overlap
            matches = [(pending.find(secret), secret) for secret in secrets
                       if secret in pending]
            position, matched = min(matches, key=lambda match: match[0]) \
                if matches else (-1, b"")
            if 0 <= position < safe_length:
                yield pending[:position] + b"***REDACTED***"
                pending = pending[position + len(matched):]
            else:
                if safe_length:
                    yield pending[:safe_length]
                pending = pending[safe_length:]
                break
    for secret in secrets:
        pending = pending.replace(secret, b"***REDACTED***")
    if pending:
        yield pending


def _sidecar_status(base_url: Optional[str] = None, timeout: float = 0.4) -> dict:
    """记忆 sidecar（独立进程）的实时状态 —— 面板只读展示，**不写任何东西**。

    面板刷新不能被 sidecar 卡住：0.4s 超时 + 连不上就算「没连上」。
    （读的是 GET /health，纯只读，不碰 data/。）
    """
    from app.agents.memory.memory_client import MemoryClient

    client = MemoryClient(base_url or "", timeout=timeout)
    health = {}
    try:
        health = client.health() or {}
    except Exception as e:  # noqa: BLE001 - 面板永远不许因为记忆服务挂掉
        health = {}
    reachable = bool(health.get("ok"))
    return {
        "reachable": reachable,
        "url": client.base_url,
        "port": health.get("port"),
        "cards": health.get("cards"),
        "cards_total": health.get("cardsTotal"),
        "models": health.get("models") or {},
        "bm25": health.get("bm25"),
        "degraded": bool(health.get("degraded")),
        "degradation": health.get("degradation") or [],
        "data_dir": health.get("dataDir") or "",
        "error": "" if reachable else (client.last_error or "没连上（sidecar 没在跑）"),
    }


def _voice_payload(timeout: float = 4.0) -> dict:
    """本机语音资产盘点（音色权重 / 情绪参考 / 服务状态）。

    **复用语音 MCP server 的同一份盘点逻辑**
    （app/infra/mcp/voice_server.py::voice_status_payload）——
    面板和工具各写一份的话，迟早会说两套（主人看到的和模型看到的对不上）。

    语音模块/服务不可达时**如实说不可达**（ok=false + 说明），
    永远返回 200，**绝不 500**。
    """
    empty = {"ok": False, "error": "", "models": [], "model_count": 0,
             "emotions": [], "emotion_count": 0, "tts": {}, "rvc": {}}
    from app.modules.voice.service import voice_service_enabled
    enabled = voice_service_enabled(_project_root())
    try:
        from app.infra.mcp.voice_server import voice_status_payload
    except Exception as e:  # noqa: BLE001 - 面板永远不许因为语音模块挂掉
        out = dict(empty)
        out["error"] = "语音模块不可用（%s）" % (str(e) or type(e).__name__)
        return out
    try:
        data = voice_status_payload(timeout=timeout, service_enabled=enabled) or {}
    except Exception as e:  # noqa: BLE001
        out = dict(empty)
        out["error"] = "语音服务没响应（%s）" % (str(e) or type(e).__name__)
        return out
    if not isinstance(data, dict) or not data:
        out = dict(empty)
        out["error"] = "语音服务没响应（盘点结果是空的）"
        return out
    data["ok"] = True
    data.setdefault("error", "")
    return data


def _memory_sidecar(base_url: Optional[str] = None, timeout: float = 2.0):
    """指向记忆 sidecar 的客户端（面板是独立进程 —— 只能走 HTTP）。"""
    from app.agents.memory.memory_client import MemoryClient
    return MemoryClient(base_url or "", timeout=timeout)


def _pet_control(base_url: Optional[str] = None, timeout: float = 8.0):
    """指向桌宠进程控制端口的客户端（设置都走它）。"""
    from app.modules.console.pet_control_client import PetControlClient
    return PetControlClient(base_url or "", timeout=timeout)


def _illustration_thumbnails(appearance: dict, root: Path) -> dict:
    """只读取当前模型下按场景命名的小图，不经过桌宠主线程传图。"""
    import base64
    from app.infra.rendering.state_motion import ILLUSTRATIONS

    if not appearance.get("illustrations") or not appearance.get("model"):
        return appearance
    folder = (root / appearance["model"]).resolve()
    if not folder.is_relative_to((root / "assets/live2d").resolve()):
        return appearance
    for item in appearance["illustrations"]:
        if item["id"] not in ILLUSTRATIONS:
            continue
        file = (folder / "desktop-pet/previews" / (item["id"] + ".webp")).resolve()
        try:
            if file.is_relative_to(folder) and file.stat().st_size <= 32768:
                item["thumbnail"] = "data:image/webp;base64," + base64.b64encode(file.read_bytes()).decode("ascii")
        except OSError:
            continue
    return appearance


def _live2d_model_state(appearance: dict) -> dict:
    """Live2D「当前模型」只有一个真值：**渲染器实际加载的那个**。

    桌宠进程那边有两个来源：
      - 渲染器的 model_dir —— 真正跑着的模型（权威）；
      - config.yaml 的 pet.live2d.model_dir —— 切换模型时写进去的
        （要重启桌宠才生效）。
    两者不一致时（换了模型还没重启），面板必须**两个都说出来** ——
    只标一个「当前」会让人以为已经换掉了。

    桌宠进程那边（app/ui/ui_controller.py）两个来源本来就各算各的：
    _live2d_models() 用 cfg 标 current，_control_appearance() 报渲染器的
    model_dir。面板不替它们选边，只把差异如实摊开。
    """
    ap = dict(appearance or {})
    renderer_model = str(ap.get("model") or "")
    configured_model = ""

    def model_path(value):
        path = Path(str(value).replace("\\", "/"))
        return (path if path.is_absolute() else _project_root() / path).resolve()

    for m in ap.get("models") or []:
        if not isinstance(m, dict):
            continue
        if renderer_model and m.get("path") \
                and model_path(renderer_model) == model_path(m["path"]):
            renderer_model = str(m["path"])
        if m.get("current"):
            configured_model = str(m.get("path") or "")
    ap["currentModel"] = renderer_model
    ap["configuredModel"] = configured_model
    ap["modelMismatch"] = bool(renderer_model and configured_model
                                and model_path(renderer_model) != model_path(configured_model))
    return ap


def _memory_payload(base_url: Optional[str] = None,
                    with_graph: bool = True) -> dict:
    """记忆 Tab 的响应体：**全部来自 sidecar**（JSON 卡片是唯一真值）。

    只读 sidecar 的端点：GET /health（活着没 / 多少张卡 / 模型状态 / 降级原因）、
    GET /stats（活跃 / 过时 / 按 kind 分布 / 两个索引的状态）、
    卡片列表（GET /list；还没实现就读 sidecar 自己报的 cards.json）。

    进程内的老记忆库（data/memory*.db + data/vectors/）已经删掉了，
    这里**不再**读任何本地记忆库文件；sidecar 不在就老实说没连上，
    依然返回 200（面板显示「没连上」，绝不是 500）。
    """
    client = _memory_sidecar(base_url)
    try:
        health = client.health(timeout=0.6) or {}
    except Exception:  # noqa: BLE001 - 面板永远不许因为记忆服务挂掉
        health = {}
    reachable = bool(health.get("ok"))
    stats = (client.stats(timeout=1.0) or {}) if reachable else {}

    items: list = []
    by_kind: dict = {}
    by_importance: dict = {}
    access_hits = 0
    if reachable:
        try:
            for view in client.all(limit=500):
                items.append({
                    "id": view.id,
                    "content": view.content,
                    "category": view.category,
                    "kind": view.kind,
                    "importance": round(view.importance, 2),
                    "created_at": view.created_at,
                    "updated_at": view.updated_at,
                    "hit_count": view.hit_count,
                })
                by_kind[view.kind] = by_kind.get(view.kind, 0) + 1
                bucket = "%.1f" % round(view.importance, 1)
                by_importance[bucket] = by_importance.get(bucket, 0) + 1
                if view.hit_count > 0:
                    access_hits += 1
        except Exception:  # noqa: BLE001
            items = []

    note = ("记忆只有 sidecar 一份真值（JSON 卡片）：data/memory_sidecar/cards.json；"
            "向量索引 / BM25 都是它派生出来的，随时可以重建。"
            if reachable else
            "记忆 sidecar 没在跑（python -m memory_sidecar serve --port 8788）——"
            "桌宠照常聊天，只是没有长期记忆。")

    graph = {"ok": False, "nodes": [], "edges": [],
             "reason": "记忆 sidecar 没在跑"}
    if reachable and with_graph:
        try:
            # 默认就把所有够格的连线都画出来；选中节点时前端只留它那几条
            graph = client.graph(limit=MEM_NET_MAX_NODES, top_k=4,
                                 mode="all", timeout=15.0)
        except Exception:  # noqa: BLE001
            graph = {"ok": False, "nodes": [], "edges": [],
                     "reason": "sidecar 没给回语义图"}
        if not graph.get("reason"):
            graph["reason"] = ""
    elif reachable:
        graph["reason"] = "（这次没要语义图）"

    return {
        "ok": reachable,
        "source": "sidecar",
        "url": client.base_url,
        "count": len(items),
        "items": items,
        "by_kind": by_kind,
        "by_importance": by_importance,
        "access_hits": access_hits,
        "stats": stats,
        "graph": graph,
        "sidecar": _sidecar_status(base_url),
        "note": note,
    }


# token 台账的 6 个桶字段（app/agents/llm/token_ledger.py 的 BUCKET_FIELDS）。
# 台账行可能多出别的字段（比如 step），这里只认这 6 个，多余字段一律忽略。


from app.modules.console.ledger_view import (
    COST_CURRENCY as COST_CURRENCY,
    COST_SYMBOL as COST_SYMBOL,
    COST_TABLE_LABEL as COST_TABLE_LABEL,
    _LEDGER_BUCKETS as _LEDGER_BUCKETS,
    _PLACEHOLDER_PRICE_CNY_PER_MILLION as _PLACEHOLDER_PRICE_CNY_PER_MILLION,

    _ledger_rows as _ledger_rows,
    _int as _int,
    _float as _float,
    _hit_rate as _hit_rate,
    _load_model_prices as _load_model_prices,
    _price_table as _price_table,
    _cost_at_ms as _cost_at_ms,
    _estimate_cost as _estimate_cost,
    _new_cost_bucket as _new_cost_bucket,
    _cost_accumulate as _cost_accumulate,
    _cost_finish as _cost_finish,
    _aggregate_ledger as _aggregate_ledger,
    _token_summary as _token_summary,
    _token_series as _token_series,
    _token_turns as _token_turns,
)

def _load_check_tool_docs():
    """加载 scripts/check_tool_docs.py（复用它的清单逻辑，不重写一遍）。"""
    import importlib.util
    path = _REPO_ROOT / "scripts" / "check_tool_docs.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(
        "dashboard_check_tool_docs", path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:
        return None
    return mod


def _reconciliation_result(force: bool = False) -> dict:
    """工具清单对账结果（scripts/check_tool_docs.py 的 collect()）。"""
    import time
    now = time.time()
    if not force:
        cached = _tools_cache.get("reconciliation")
        if cached and now - _tools_cache.get("ts", 0) < _TOOLS_TTL:
            return cached
    mod = _load_check_tool_docs()
    if mod is None:
        return {"available": False,
                "error": "scripts/check_tool_docs.py 找不到或加载失败",
                "live_count": 0, "errors": []}
    try:
        result = mod.collect(strict_docs=False)
    except Exception as e:
        return {"available": False, "error": f"对账失败：{e}",
                "live_count": 0, "errors": []}
    result["available"] = True
    result["error"] = None
    _tools_cache["reconciliation"] = result
    _tools_cache["ts"] = now
    return result


def _reconciliation_summary(recon: dict) -> dict:
    """对账结果的人看的摘要（阻断类差异 + 覆盖类差异）。"""
    sources = {}
    for name, src in (recon.get("sources") or {}).items():
        diff = src.get("diff") or {}
        sources[name] = {
            "only_in_source": list(diff.get("only_in_source") or []),
            "only_in_live": list(diff.get("only_in_live") or []),
            "both": len(diff.get("both") or []),
            "allowlisted": list(diff.get("allowlisted") or []),
            "note": src.get("note"),
        }
    errors = list(recon.get("errors") or [])
    return {
        "available": bool(recon.get("available")),
        "error": recon.get("error"),
        "live_count": _int(recon.get("live_count")),
        "error_count": len(errors),
        "errors": errors,
        "sources": sources,
        "phantoms": recon.get("phantoms") or [],
    }


def _trace_tool_stats(trace_db) -> dict:
    """工具调用次数 / 失败次数（从 traces.db 的 tool 事件里数）。

    优先读取结构化 status，旧事件按工具契约的失败前缀兜底。
    已明确成功的结果可以包含「错误示例」等说明，不应被误计为失败。
    """
    stats: dict = {}
    if not trace_db or not Path(trace_db).is_file():
        return stats
    try:
        conn = sqlite3.connect("file:" + Path(trace_db).as_posix() + "?mode=ro",
                               uri=True)
    except Exception:
        return stats
    try:
        # 逐行读取保持内存有界；实测复杂 JSON SQL 聚合比这条路径更慢。
        for (payload,) in conn.execute("SELECT payload_json FROM events WHERE kind='tool'"):
            try:
                obj = json.loads(payload or "{}")
            except (ValueError, TypeError):
                continue
            if not isinstance(obj, dict):
                continue
            name = str(obj.get("name") or obj.get("tool_name") or "")
            if not name:
                continue
            rec = stats.setdefault(name, {"calls": 0, "failures": 0})
            rec["calls"] += 1
            result = obj.get("result")
            envelope = result if isinstance(result, dict) else {}
            status = obj.get("status") or envelope.get("status")
            text = str(envelope.get("data", "") if envelope else result or "")
            if (status in {"error", "denied", "failed", "rejected", "cancelled"}
                    or status is None and text.lstrip().startswith(("错误", "失败", "未安装", "Error:"))):
                rec["failures"] += 1
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return stats


def _trace_signature(trace_db):
    if not trace_db:
        return None
    path = Path(trace_db).resolve()
    signature = [str(path)]
    for candidate in (path, Path(str(path) + "-wal")):
        try:
            stat = candidate.stat()
            signature.append((stat.st_mtime_ns, stat.st_size))
        except OSError:
            signature.append(None)
    return tuple(signature)


def _tool_inventory(trace_db, force: bool = False) -> dict:
    """工具清单 + 风险等级 + 解锁等级 + 调用统计 + 对账结果。

    数字**不写死**：实际数量来自下面的盘点（数据源是 check_tool_docs.py 的对账结果），
    这里只给人看一句话 —— 工具集变了，写死的数字就会过期。"""
    import time
    now = time.time()
    signature = _trace_signature(trace_db)
    if not force:
        cached = _tools_cache.get("inventory")
        if (cached and signature == _tools_cache.get("inventory_signature")
                and now - _tools_cache.get("inventory_ts", 0) < _TOOLS_TTL):
            return cached

    recon = _reconciliation_result(force=force)
    builtin = list(recon.get("live_builtin") or [])
    mcp = list(recon.get("live_mcp") or [])
    mcp_by_server = dict(recon.get("mcp_by_server") or {})

    risk: dict = {}
    confirmations = {}
    try:
        from app.agents.tools._risk import TOOL_RISK_LEVEL, requires_confirmation
        risk = {k: _int(v) for k, v in TOOL_RISK_LEVEL.items()}
        confirmations = {name: requires_confirmation(name) for name in builtin + mcp}
    except Exception:
        pass

    unlock: dict = {}
    mcp_default_level = 8
    try:
        from app.core.configuration.companion_config import companion_config
        levels = companion_config.tool_unlock.levels or {}
        for lvl, names in levels.items():
            for name in names or []:
                unlock[str(name)] = _int(lvl)
        mcp_default_level = _int(companion_config.tool_unlock.mcp_default_level)
    except Exception:
        unlock = {}

    server_of: dict = {}
    for server, names in mcp_by_server.items():
        for name in names or []:
            server_of[str(name)] = str(server)

    rows = []
    for name in builtin:
        rows.append({"name": name, "source": "builtin", "server": None})
    for name in mcp:
        rows.append({"name": name, "source": "mcp",
                     "server": server_of.get(str(name))})

    stats = _trace_tool_stats(trace_db)
    allow = _tool_allowlist_status([r["name"] for r in rows])
    allowed_set = set(allow.get("allowed") or [])
    for row in rows:
        name = row["name"]
        row["allowlisted"] = name in allowed_set
        row["risk_level"] = risk.get(name)
        row["requires_confirmation"] = confirmations.get(name)
        row["risk_label"] = {0: "SAFE", 1: "LOW", 2: "MEDIUM", 3: "HIGH",
                             4: "IRREVERSIBLE"}.get(row["risk_level"])
        row["unlock_level"] = (unlock.get(name) if row["source"] == "builtin"
                               else mcp_default_level)
        st = stats.get(name) or {"calls": 0, "failures": 0}
        row["calls"] = _int(st.get("calls"))
        row["failures"] = _int(st.get("failures"))
        row["failure_rate"] = (round(row["failures"] / row["calls"], 4)
                               if row["calls"] else 0.0)

    out = {
        "available": bool(recon.get("available")),
        "count": len(rows),
        "builtin_count": len(builtin),
        "mcp_count": len(mcp),
        "mcp_by_server": mcp_by_server,
        "unlock_total": len(unlock),
        "mcp_default_level": mcp_default_level,
        "tools": rows,
        "allowlist": allow,
        "reconciliation": _reconciliation_summary(recon),
    }
    _tools_cache["inventory"] = out
    _tools_cache["inventory_ts"] = now
    _tools_cache["inventory_signature"] = signature
    return out


def _tool_allowlist_status(names: list) -> dict:
    """执行期白名单（companion_config.yaml 的 tool_allowlist 段）状态。

    口径跟工具层**同一份**（app/agents/tools/_core.load_tool_allowlist）：
    精确名命中 or 命中某个前缀桶 = 放行；否则**执行期一律拒绝**
    （模型硬点名也拦得住）。

    yaml 里没有该段 -> 运行期退回基线快照（全放行），面板如实这么说，
    绝不假装有一份白名单。
    """
    out = {
        "available": False, "exact_count": 0, "prefixes": [],
        "allowed": [], "blocked": [],
        "dead_entries": [], "dead_prefixes": [], "note": "",
    }
    names = [str(n) for n in (names or [])]
    policy = None
    default_prefixes = ()
    try:
        from app.agents.tools._core import (DEFAULT_ALLOWLIST_PREFIXES,
                                            load_tool_allowlist)
        default_prefixes = DEFAULT_ALLOWLIST_PREFIXES
        policy = load_tool_allowlist(force=True)
    except Exception:  # noqa: BLE001 - 读不到 yaml 不该让面板崩
        policy = None
    if policy is None:
        out["allowed"] = names
        out["note"] = ("companion_config.yaml 里没有 tool_allowlist 段 —— "
                       "运行期退回基线快照（全部放行）")
        return out
    exact = set(policy.exact or ())
    prefixes = tuple(p for p in (policy.prefixes or default_prefixes) if p)
    out["available"] = True
    out["exact_count"] = len(exact)
    out["prefixes"] = list(prefixes)
    for n in names:
        if n in exact or any(n.startswith(p) for p in prefixes):
            out["allowed"].append(n)
        else:
            out["blocked"].append(n)
    live = set(names)
    out["dead_entries"] = sorted(exact - live)
    out["dead_prefixes"] = sorted(p for p in prefixes
                                  if not any(n.startswith(p) for n in live))
    out["note"] = ("放行 %d 个 / 拦截 %d 个（执行期硬拒，模型硬点名也拦得住）"
                   % (len(out["allowed"]), len(out["blocked"])))
    return out



#: 控制台「配置编辑」允许改的 config.yaml 段/字段。
#: 值 = (类型, 约束)；类型：bool / int / str / enum / secret。
#: enum 的约束是允许值列表；其余为默认值（secret 用空串占位）。
_CONFIG_EDITABLE = {
    "reminder": {"enabled": ("bool", False)},
    "app": {
        "open_chat_on_start": ("bool", False),
        "start_minimized": ("bool", False),
        "log_level": ("str", "INFO"),
    },
    "multimodal": {
        "enabled": ("bool", False),
        "desktop_vision_use_chat": ("bool", False),
        "provider": ("enum", ["auto", "minimax", "openai"]),
        "base_url": ("url", ""),
        "api_key": ("secret", ""),
        "video_base_url": ("url", ""),
        "image_model": ("str", ""),
        "video_model": ("str", ""),
        "audio_model": ("str", ""),
        "aspect_ratio": ("enum", ["1:1", "16:9", "4:3", "3:2", "2:3", "3:4", "9:16", "21:9"]),
        "video_resolution": ("enum", ["480P", "768P", "2K"]),
        "video_timeout_s": ("int", 600),
        "audio_voice_id": ("str", "female-yujie"),
    },
    "brain": {
        "tools_enabled": ("bool", True),
        "tavily_key": ("secret", ""),
    },
    "asr": {
        "enabled": ("bool", False),
        "model_size": ("enum", ["tiny", "base", "small", "medium", "large-v3"]),
        "language": ("str", "zh"),
    },
    "mcp": {"enabled": ("bool", False), "call_timeout": ("int", 30)},
    "chat": {"show_tool_steps": ("bool", True), "request_timeout_s": ("int", 20)},
    "window": {"show_in_taskbar": ("bool", False)},
}


def _coerce_config_value(kind: str, raw, extra) -> Any:
    """把前端提交的单个值转成合法配置值；非法返回 None。"""
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        return bool(raw)
    if kind == "int":
        try:
            return max(0, int(float(raw)))
        except (TypeError, ValueError):
            return None
    if kind == "enum":
        s = str(raw or "").strip()
        return s if s in (extra or []) else None
    if kind == "secret":
        s = str(raw or "").strip()
        # 面板回显的是掩码 / 留空 = 不改
        if not s or "*" in s or set(s) <= set("*"):
            return None
        return s
    if kind == "url":
        from urllib.parse import urlsplit
        value = str(raw or "").strip().rstrip("/")
        if not value:
            return ""
        try:
            url = urlsplit(value)
            if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
                return None
            if url.port is not None and not 1 <= url.port <= 65535:
                return None
        except ValueError:
            return None
        return value
    return str(raw if raw is not None else "").strip()


def _config_edit_view(raw: dict, cfg) -> dict:
    """控制台可编辑配置；密钥只返回是否配置及其来源。"""
    def _pick(obj, field, default):
        try:
            v = getattr(obj, field, default)
            return default if v is None else v
        except Exception:  # noqa: BLE001
            return default

    edit = {
        "reminder": {"enabled": bool(_pick(cfg.reminder, "enabled", True))},
        "app": {
            "open_chat_on_start": bool(_pick(cfg.app, "open_chat_on_start", False)),
            "start_minimized": bool(_pick(cfg.app, "start_minimized", False)),
            "log_level": str(_pick(cfg.app, "log_level", "INFO")),
        },
        "brain": {
            "tools_enabled": bool(_pick(cfg.brain, "tools_enabled", True)),
        },
        "asr": {
            "enabled": bool(_pick(cfg.asr, "enabled", False)),
            "model_size": str(_pick(cfg.asr, "model_size", "base")),
            "language": str(_pick(cfg.asr, "language", "zh")),
        },
        "mcp": {
            "enabled": bool(_pick(cfg.mcp, "enabled", False)),
            "call_timeout": int(_pick(cfg.mcp, "call_timeout", 30)),
        },
        "chat": {
            "show_tool_steps": bool(_pick(cfg.chat, "show_tool_steps", True)),
            "request_timeout_s": int(_pick(cfg.chat, "request_timeout_s", 20)),
        },
        "window": {"show_in_taskbar": bool(_pick(cfg.window, "show_in_taskbar", False))},
        "pet_live2d": {"model_dir": str(_pick(cfg.pet.live2d, "model_dir", ""))},
    }
    # multimodal 不在 Config（extra=ignore）—— 从 raw YAML 读
    mm = raw.get("multimodal") if isinstance(raw, dict) else None
    mm = mm if isinstance(mm, dict) else {}
    edit["multimodal"] = {
        "desktop_vision_use_chat": mm.get("desktop_vision_use_chat") is True,
        "enabled": mm.get("enabled", True) not in (False, "false", "0", 0, ""),
        "provider": str(mm.get("provider", "auto")),
        "base_url": str(mm.get("base_url") or ""),
        "video_base_url": str(mm.get("video_base_url") or ""),
        "image_model": str(mm.get("image_model", "")),
        "video_model": str(mm.get("video_model", "")),
        "audio_model": str(mm.get("audio_model", "")),
        "aspect_ratio": str(mm.get("aspect_ratio") or "1:1"),
        "video_resolution": str(mm.get("video_resolution") or "768P").upper(),
        "video_timeout_s": mm.get("video_timeout_s", 600),
        "audio_voice_id": str(mm.get("audio_voice_id") or "female-yujie"),
    }
    llm = raw.get("llm") or {}
    key = str(mm.get("api_key") or os.environ.get("MULTIMODAL_API_KEY") or llm.get("api_key") or "").strip()
    edit["multimodal"]["api_key"] = {"configured": bool(key), "length": len(key)}
    edit["multimodal"]["api_key_source"] = (
        "multimodal" if mm.get("api_key") else "environment" if os.environ.get("MULTIMODAL_API_KEY")
        else "llm" if llm.get("api_key") else "none"
    )
    edit["multimodal"]["effective_base_url"] = str(mm.get("base_url") or os.environ.get("MULTIMODAL_BASE_URL") or llm.get("base_url") or "")
    tk = ""
    if isinstance(raw, dict):
        tk = str((raw.get("brain") or {}).get("tavily_api_key", ""))
    edit["brain"]["tavily_key"] = {"configured": bool(tk), "length": len(tk)}
    return edit


def _apply_config_update(payload: dict) -> tuple[dict, list, list, list]:
    """校验并整理前端提交的配置编辑 → (sections, applied, rejected, restart)。

    只收 _CONFIG_EDITABLE 白名单里的字段；返回的 sections 可直接给
    save_config_sections() 写回 config.yaml。
    """
    sections: dict[str, dict] = {}
    applied: list[str] = []
    rejected: list[str] = []
    restart: list[str] = []
    for sec, fields in (payload or {}).items():
        if not isinstance(fields, dict):
            continue
        if sec == "pet_live2d":
            # 平铺的 Live2D 模型目录 → 嵌套 pet.live2d.model_dir
            v = _coerce_config_value("str", fields.get("model_dir"), "")
            if v is None or v == "":
                rejected.append("pet.live2d.model_dir")
            else:
                sections.setdefault("pet", {}).setdefault("live2d", {})["model_dir"] = v
                applied.append("pet.live2d.model_dir")
                restart.append("pet.live2d.model_dir")
            continue
        spec = _CONFIG_EDITABLE.get(sec)
        if not spec:
            continue
        out_fields = {}
        for fname, (kind, extra) in spec.items():
            if fname not in fields:
                continue
            v = _coerce_config_value(kind, fields[fname], extra)
            if v is None:
                if kind == "secret" and (not fields[fname] or "*" in str(fields[fname])):
                    continue
                rejected.append(f"{sec}.{fname}")
                continue
            if sec == "multimodal" and fname == "video_timeout_s" and not 5 <= v <= 900:
                rejected.append(f"{sec}.{fname}")
                continue
            out_fields[fname] = v
            applied.append(f"{sec}.{fname}")
            if sec != "multimodal":
                restart.append(f"{sec}.{fname}")
        if out_fields:
            if sec == "brain" and "tavily_key" in out_fields:
                out_fields["tavily_api_key"] = out_fields.pop("tavily_key")
            sections.setdefault(sec, {}).update(out_fields)
    return sections, applied, rejected, restart

def _effective_config(root: Path) -> dict:
    """生效配置：模型 / base_url / 温度 / max_tokens / 解锁表。

    API key 永远不返回原值 —— 只报"配没配 + 多长 + 是不是占位符"。
    """
    out = {
        "model": None, "base_url": None, "temperature": None,
        "max_tokens": None, "stream": None, "timeout": None,
        "api_key": {"configured": False, "length": 0, "valid": False},
        "unlock": {"levels": {}, "mcp_default_level": 8, "count": 0},
        "config_path": str(root / "config.yaml"),
        "error": None,
        "edit": {},
    }
    cfg = None
    raw: dict = {}
    try:
        raw = _yaml_load(root / "config.yaml") or {}
    except Exception:
        raw = {}
    try:
        from app.core.configuration.config import load_config
        cfg = load_config(root / "config.yaml")
    except Exception as e:
        out["error"] = f"读 config 失败：{e}"
    if cfg is not None:
        try:
            key = str(cfg.llm.api_key or "")
            out["model"] = cfg.llm.model
            out["base_url"] = cfg.llm.base_url
            out["temperature"] = cfg.llm.temperature
            out["max_tokens"] = cfg.llm.max_tokens
            out["stream"] = cfg.llm.stream
            out["timeout"] = cfg.llm.timeout
            out["api_key"] = {
                "configured": bool(key),
                "length": len(key),
                "valid": bool(cfg.has_api_key()),
            }
            from app.modules.voice.service import voice_service_enabled, voice_character
            speech = voice_character(root)
            speech_prefix = {"xiaomi": "xiaomi", "minimax": "minimax", "openai": "openai_tts"}.get(speech.tts_engine)
            speech_ref = speech.xiaomi_ref_audio if speech.tts_engine == "xiaomi" else speech.gptsovits_ref_audio
            out["speech"] = {
                "service_enabled": voice_service_enabled(root, default=cfg.character.voice_service_enabled),
                "enabled": speech.tts_enabled,
                "engine": speech.tts_engine,
                "key_configured": bool(getattr(speech, speech_prefix + "_api_key")) if speech_prefix else False,
                "reference_exists": bool(speech_ref and (root / speech_ref).is_file()),
            }
        except Exception as e:
            out["error"] = f"读 config 失败：{e}"
    else:
        llm = raw.get("llm") or {}
        out["model"] = llm.get("model")
        out["base_url"] = llm.get("base_url")
        out["temperature"] = llm.get("temperature")
        out["max_tokens"] = llm.get("max_tokens")
        out["stream"] = llm.get("stream")
        out["timeout"] = llm.get("timeout")
    out["edit"] = _config_edit_view(raw, cfg)
    try:
        from app.core.configuration.companion_config import companion_config
        levels = companion_config.tool_unlock.levels or {}
        out["unlock"] = {
            "levels": {str(k): list(v or []) for k, v in sorted(levels.items())},
            "mcp_default_level": _int(companion_config.tool_unlock.mcp_default_level),
            "count": sum(len(v or []) for v in levels.values()),
        }
    except Exception:
        pass
    return out


def _pet_status(data_dir: Path) -> dict:
    """桌宠状态：体力 / 饱食 / 饮水 / 心情 / 健康 / 好感 / 等级 / 工具解锁进度。"""
    path = data_dir / "pet_state.json"
    out = {
        "path": str(path), "exists": path.is_file(),
        "strength": 0.0, "strength_food": 0.0, "strength_drink": 0.0,
        "feeling": 0.0, "health": 0.0, "level": 1, "max_level": 10,
        "exp": 0.0, "likability": 0.0, "mode": None, "money": 0.0,
        "unlock_progress": {"level": 1, "unlocked_tools": 0, "total_tools": 0,
                            "percent": 0.0},
        "error": None,
    }
    state = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text("utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except Exception as e:
            out["error"] = f"读 pet_state 失败：{e}"
    for key in ("strength", "strength_food", "strength_drink", "feeling",
                "health", "exp", "likability", "money"):
        out[key] = _float(state.get(key))
    out["mode"] = state.get("mode")

    total = 0
    unlocked = 0
    max_level = 10
    levels: dict = {}
    try:
        from app.core.configuration.companion_config import companion_config
        max_level = max(1, _int(companion_config.leveling.max_level))
        levels = companion_config.tool_unlock.levels or {}
    except Exception:
        pass
    # 等级上限跟着 yaml 走：工具解锁表最高就 max_level 级。
    # 旧存档可能留着越界等级（老版本算出过 Lv.30），显示不存在的等级
    # 会让人以为「早就满级了还差什么」—— 钳回上限再算解锁进度。
    out["level"] = max(1, min(max_level, _int(state.get("level")) or 1))
    out["max_level"] = max_level
    total = sum(len(v or []) for v in levels.values())
    unlocked = sum(len(v or []) for lvl, v in levels.items()
                   if _int(lvl) <= out["level"])
    out["unlock_progress"] = {
        "level": out["level"],
        "unlocked_tools": unlocked,
        "total_tools": total,
        "percent": round(unlocked / total * 100, 1) if total else 0.0,
    }
    return out


_CRASH_SIGNATURES = ("access violation", "fatal exception", "segfault",
                     "Windows fatal exception", "崩溃")


def _health_report(data_dir: Path, trace_db) -> dict:
    """进程健康：429 限流 / 崩溃 / 账本污染 / data/ 文件体检。"""
    out = {
        "rate_limited": {"count": 0, "last_ts": 0.0, "samples": []},
        "crashes": {"count": 0, "last_ts": 0.0, "samples": []},
        "ledger": {"available": False, "polluted": False, "sessions": [],
                   "note": None},
        "files": [],
        "error": None,
    }
    if trace_db and Path(trace_db).is_file():
        try:
            conn = sqlite3.connect("file:" + Path(trace_db).as_posix()
                                   + "?mode=ro", uri=True)
        except Exception:
            conn = None
        if conn is not None:
            try:
                for ts, payload in conn.execute(
                        "SELECT ts, payload_json FROM events WHERE kind='error'"):
                    try:
                        obj = json.loads(payload or "{}")
                    except Exception:
                        obj = {}
                    msg = str((obj or {}).get("message") or payload or "")
                    low = msg.lower()
                    if "429" in msg or "rate_limit" in low or "tpm/rpm" in low:
                        out["rate_limited"]["count"] += 1
                        out["rate_limited"]["last_ts"] = max(
                            out["rate_limited"]["last_ts"], _float(ts))
                        if len(out["rate_limited"]["samples"]) < 5:
                            out["rate_limited"]["samples"].append(msg[:200])
                    if any(sig.lower() in low for sig in _CRASH_SIGNATURES):
                        out["crashes"]["count"] += 1
                        out["crashes"]["last_ts"] = max(
                            out["crashes"]["last_ts"], _float(ts))
                        if len(out["crashes"]["samples"]) < 5:
                            out["crashes"]["samples"].append(msg[:200])
            except Exception:
                pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    summary = _token_summary(data_dir)
    out["ledger"] = {
        "available": bool(summary.get("available")),
        "polluted": False,
        "sessions": summary.get("by_session") or [],
        "note": None,
    }
    # by_session 是 {session_id: 聚合} —— 迭代出来是 session_id 字符串，
    # 之前当成 dict 取 .get 会 AttributeError（/api/health 直接 500）。
    foreign = [str(sid) for sid in (summary.get("by_session") or {})
               if not str(sid).endswith(":main")]
    if foreign:
        out["ledger"]["polluted"] = True
        out["ledger"]["note"] = (
            f"{len(foreign)} 个会话不是正式会话（session_id 不以 :main 结尾），"
            "疑似基线/测试流量")

    try:
        for child in sorted(data_dir.iterdir()):
            if not child.is_file():
                continue
            try:
                size = child.stat().st_size
            except OSError:
                size = 0
            out["files"].append({"name": child.name, "bytes": size})
    except Exception as e:
        out["error"] = f"列 data/ 失败：{e}"
    return out


# --------------------------------------------------------------------------
# 危险操作前的备份：**只打包这次操作真正会动的文件**。
#
# 原来三个维护端点（backup / reset-ledger / reconciliation）都调
# _backup_data_dir() 把**整个** data/ 打成 zip —— 里面混着 ~289MB 的
# langchain_checkpoints.db（应用自己都按 512KB 上限 prune 它，见
# §app/agents/runtime/langchain_agent.py§ 的 _prune_bloated_checkpoint()）。
# 于是「重置一下 token 账本」也要先付 289MB 的代价。
#
# 备份 data/ 下的数据库、台账和文本存档，按操作限定范围：
#   * reset-ledger   → 只备份它要清空的那一个账本文件；
#   * reconciliation → 只读注册表与文档，一个字节都不写 → **不用备份**；
#   * backup         → 全量备份，但默认**排除** checkpoint 库
#                      （要打包得显式 ?include_checkpoints=1）。
# --------------------------------------------------------------------------

# 运行时 checkpoint 库：应用自己会 prune（上限 512KB），默认不进备份包。
CHECKPOINT_DB_NAME = "langchain_checkpoints.db"

_CHECKPOINT_EXCLUDE_REASON = (
    "langchain_checkpoints.db 是运行时 checkpoint 状态（仓库里 ~289MB），"
    "应用自己会按 512KB 上限 prune 它，默认**不进**备份包；"
    "要把它一起打包请显式加 ?include_checkpoints=1")
_CHECKPOINT_INCLUDE_REASON = (
    "已按 ?include_checkpoints=1 显式 opt-in，checkpoint 库一起打进包里")


def _pack_files(srcs, dest_dir: Path, archive_name: str) -> dict:
    """把给定的一批文件打成 zip（只复制，不删、不改原文件）。

    返回统一的形状：archive（归档路径）/ bytes（归档大小）/ files（文件名单）/
    packed（每个文件的字节数）/ skipped（打不进去的）/ error。
    """
    import zipfile
    import sqlite3
    import tempfile
    from contextlib import closing
    dest_dir = Path(dest_dir)
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False, "dir": str(dest_dir), "archive": None,
                "bytes": 0, "packed": [], "files": [], "skipped": [],
                "noop": False, "error": str(e)}
    archive = dest_dir / archive_name
    packed = []
    skipped = []
    try:
        with tempfile.TemporaryDirectory(prefix="pet-backup-") as temporary, \
                zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            for src in srcs:
                src = Path(src)
                try:
                    if not src.is_file():
                        raise FileNotFoundError(str(src))
                    packed_src = src
                    if src.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
                        packed_src = Path(temporary) / src.name
                        with closing(sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)) as source:
                            with closing(sqlite3.connect(packed_src)) as snapshot:
                                source.backup(snapshot)
                    zf.write(packed_src, arcname=src.name)
                    packed.append({"name": src.name,
                                   "bytes": packed_src.stat().st_size})
                except (OSError, sqlite3.Error) as e:
                    skipped.append({"name": src.name, "error": str(e)})
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "dir": str(dest_dir), "archive": str(archive),
                "bytes": 0, "packed": packed,
                "files": [p["name"] for p in packed],
                "skipped": skipped, "noop": False, "error": str(e)}
    return {
        "ok": not skipped,
        "dir": str(dest_dir),
        "archive": str(archive),
        "bytes": archive.stat().st_size if archive.exists() else 0,
        "packed": packed,
        "files": [p["name"] for p in packed],
        "skipped": skipped,
        "noop": False,
        "error": "部分必需文件未能备份" if skipped else None,
    }


def _backup_files(data_dir: Path, stamp: str, names, label: str) -> dict:
    """只备份**指定的几个文件**（这次操作真正会动的那些）。"""
    data_dir = Path(data_dir)
    names = list(names)
    result = _pack_files([data_dir / n for n in names],
                         data_dir / "backups" / stamp,
                         f"{label}-{stamp}.zip")
    result["reason"] = "只备份这次操作会动的文件：" + "、".join(names)
    return result


def _backup_noop(reason: str) -> dict:
    """「这次不需要备份」—— 也要给前端一个统一形状的返回。"""
    return {"ok": True, "dir": None, "archive": None, "bytes": 0,
            "packed": [], "files": [], "skipped": [],
            "noop": True, "reason": reason, "error": None}


def _backup_data_dir(data_dir: Path, stamp: str,
                     include_checkpoints: bool = False) -> dict:
    """全量备份 data/：打包 data/*.db + *.jsonl + *.txt 到 data/backups/<时间戳>/。

    默认**排除** langchain_checkpoints.db（~289MB 运行时状态，应用自己会 prune），
    需要时用 ?include_checkpoints=1 显式 opt-in。
    """
    data_dir = Path(data_dir)
    srcs = []
    for pattern in ("*.db", "*.jsonl", "*.txt"):
        for src in sorted(data_dir.glob(pattern)):
            if src.is_file():
                srcs.append(src)
    excluded = []
    if not include_checkpoints:
        kept = []
        for src in srcs:
            if src.name == CHECKPOINT_DB_NAME:
                excluded.append(src.name)
            else:
                kept.append(src)
        srcs = kept
    result = _pack_files(srcs, data_dir / "backups" / stamp,
                         f"data-{stamp}.zip")
    checkpoints = {
        "name": CHECKPOINT_DB_NAME,
        "requested": bool(include_checkpoints),
        "included": CHECKPOINT_DB_NAME in result.get("files", []),
        "excluded": excluded,
        "reason": (_CHECKPOINT_INCLUDE_REASON if include_checkpoints
                   else _CHECKPOINT_EXCLUDE_REASON),
    }
    result["checkpoints"] = checkpoints
    result["reason"] = ("全量备份 data/ 的 *.db + *.jsonl + *.txt；"
                        + checkpoints["reason"])
    return result

# 危险操作的结果日志（面板用 /api/maintenance/status 显示"刚才做了什么"）。
_DANGEROUS_OPS_LOG: dict = {}


def _remember_dangerous_op(name: str, result: dict) -> None:
    """记一次危险操作的结果（只留最近 20 条，不落盘）。"""
    result = dict(result)
    result["at"] = time.time()
    _DANGEROUS_OPS_LOG[name] = result
    if len(_DANGEROUS_OPS_LOG) > 20:
        for key in list(_DANGEROUS_OPS_LOG)[:-20]:
            _DANGEROUS_OPS_LOG.pop(key, None)


def _backup_stamp() -> str:
    import datetime
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def create_app(trace_db: str | Path,
               sidecar_url: Optional[str | Path] = None,
               pet_control_url: Optional[str | Path] = None):
    """构造 FastAPI app。

    sidecar_url：记忆 sidecar 的地址（面板是独立进程，记忆只走 HTTP 读它）。
    传 None / 空串就用默认地址（http://127.0.0.1:8788，端口可被环境变量覆盖）。

    pet_control_url：桌宠进程的控制端口（设置都搬进控制台了，改设置要靠它
    实时驱动运行中的桌宠）。传 None / 空串就是「桌宠没连上」。
    """
    try:
        from fastapi import FastAPI, HTTPException
        from fastapi.responses import HTMLResponse, Response
    except ImportError as e:
        raise RuntimeError("需要 fastapi：pip install fastapi") from e

    # TraceRecorder 复用一条长连接（见 app/agents/runtime/trace.py），
    # 以前每个请求新建一个 recorder（等于每请求开一条连接 + 跑一次建表 DDL），
    # 现在整个 app 共用一个。
    from app.agents.runtime.trace import TraceRecorder
    _recorder = TraceRecorder(trace_db)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        try:
            _sleep_service.start_scheduler()
            _mail_service.start()
            _app.state.voice_jobs.start()
            yield
        finally:
            _app.state.voice_jobs.stop()
            _mail_service.stop()
            try:
                _sleep_service.stop_scheduler()
            except Exception:  # noqa: BLE001
                pass
            try:
                _recorder.close()
            except Exception:  # noqa: BLE001
                pass

    app = FastAPI(title="Desktop Pet Agent Dashboard", lifespan=_lifespan)
    app.state.trace_recorder = _recorder
    from app.modules.console.navigation import register_navigation_routes
    register_navigation_routes(app)

    # 项目总览面板的路径解析：
    #   data/ 跟着 trace db 走（面板就是被 --trace-db 指到 data/ 的），
    #   配置文件跟着仓库根走（config.yaml + app/core/configuration/companion_config.yaml）。
    _data_dir = _resolve_data_dir(trace_db)
    _root = _project_root()

    # 记忆「睡觉」服务：定时整理记忆（归组 / 模糊 / 遗忘）。
    from app.modules.console.memory_sleep import MemorySleepService
    _sleep_service = MemorySleepService(
        _data_dir, sidecar_url=str(sidecar_url or ""), project_root=_root,
    )

    # 桌宠进程的控制端口：设置 Tab 靠它实时驱动运行中的桌宠。
    _control_url = str(pet_control_url or "")

    from app.modules.console.chat import register_chat_routes
    register_chat_routes(app, lambda: _pet_control(_control_url, timeout=2))
    from fastapi.staticfiles import StaticFiles
    if (_root / "docs" / "demo").is_dir():
        app.mount("/demo", StaticFiles(directory=_root / "docs" / "demo", html=True), name="demo")

    from app.modules.console.inbox import register_inbox_routes
    _mail_service = register_inbox_routes(
        app, data_dir=_data_dir, project_root=_root, recorder=_recorder,
        control=lambda: _pet_control(_control_url, timeout=1.5),
        pet_status=lambda: _pet_status(_data_dir),
        character=lambda: (_yaml_load(_root / "config.yaml").get("character") or {}).get("name", "桌宠"),
    )

    # API key 兜底脱敏：即使某个端点不小心把 key 写进了响应体，
    # 这个中间件也会把它替换掉。
    _secrets = _secret_values(_root)

    #: 例外：密钥「小眼睛」这两个端点是**故意**返回原值的（主人明确要看）。
    #: 它们只回一个字段，别的一律照常脱敏 —— 脱敏网不能为了看自己的 Key 整个拆掉。
    _secret_reveal_paths = ("/api/settings/secret", "/api/config/secret")

    @app.middleware("http")
    async def _redact_secrets(request, call_next):
        error = local_request_error(
            request.headers,
            test_client=bool(request.client and request.client.host == "testclient"),
        )
        if error:
            from fastapi.responses import JSONResponse
            return JSONResponse({"ok": False, "error": error}, status_code=403)
        response = await call_next(request)
        if request.url.path in _secret_reveal_paths:
            response.headers["Cache-Control"] = "no-store"
            return response
        from starlette.concurrency import run_in_threadpool
        _secrets.update(await run_in_threadpool(_secret_values, _root))
        content_type = response.headers.get("content-type", "")
        if not _secrets or not (
                "json" in content_type or content_type.startswith("text/")
                or "javascript" in content_type):
            return response
        response.body_iterator = _redacted_chunks(response.body_iterator, _secrets)
        for header in ("content-length", "etag"):
            if header in response.headers:
                del response.headers[header]
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return Response(
            content=_HTML_PAGE.replace("__MEM_MAX_NODES__", str(MEM_NET_MAX_NODES)),
            headers={"Cache-Control": "no-store"},
        )

    from app.modules.console.run_routes import run_router
    app.include_router(run_router(_recorder))

    @app.get("/api/companion")
    def companion(decision_limit: int = 30, outcome_limit: int = 30):
        """桌宠养成面板：当前 PetState + yaml 配置 + trace 日志。

        注意这里是**同步 def**（不是 async def）：FastAPI 会把同步端点丢到线程池，
        不会占住 uvicorn 的事件循环。原来写成 async def 却在里面做同步的全量
        文件解析 —— 实测单请求 69.5 ms，把整个 Dashboard 服务堵死
        （两个并发请求耗时比 2.10x = 完全串行）。

        数据源：
          - state: data/pet_state.json（yaml persistence.file 配置）
          - trace: data/companion_log.txt（JSON-line，增量解析）
          - config: app/core/configuration/companion_config.yaml（实时读）
        """
        from app.core.configuration.companion_config import companion_config
        cfg = companion_config

        # 读 pet_state.json
        ps_path = Path(cfg.persistence.file)
        if not ps_path.is_absolute():
            ps_path = _root / ps_path
        state_data = {}
        if ps_path.is_file():
            try:
                state_data = json.loads(ps_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                state_data = {}
        from app.modules.pet.state import PetState
        from dataclasses import asdict
        state = PetState.from_dict(state_data)
        state_for_ui = {key: getattr(state, key) for key in (
            "strength_food", "feeling", "level", "exp", "likability", "version")}
        state_for_ui["quantize"] = state.quantize()

        # 读 companion_log.txt（增量解析：只解析新增的行）
        log_path = Path(cfg.trace.log_file)
        if not log_path.is_absolute():
            log_path = _root / log_path
        decisions, outcomes = _read_companion_log(log_path)
        # 倒序 (新→旧), 前端取前 N
        decisions.sort(key=lambda r: r.get("ts", 0), reverse=True)
        outcomes.sort(key=lambda r: r.get("ts", 0), reverse=True)

        # 抽 yaml 配置关键字段
        ev = cfg.event_hooks
        cfg_dump = {
            "range_satiety":   f"{cfg.satiety.minimum:.0f}..{cfg.satiety.maximum:.0f} (init {cfg.satiety.initial:.0f})",
            "range_mood":      f"{cfg.mood.minimum:.0f}..{cfg.mood.maximum:.0f} (init {cfg.mood.initial:.0f})",
            "range_favor":     f"{cfg.favor.minimum:.0f}..{cfg.favor.maximum:.0f} (init {cfg.favor.initial:.0f})",
            "level_max":       cfg.leveling.max_level,
            "exp_base":        cfg.leveling.base,
            "exp_pow":         cfg.leveling.exp,
            "exp_to_next_lv2": cfg.leveling.threshold(2),
            "satiety_per_hour":       cfg.time_decay.satiety_per_hour,
            "mood_no_interact_48h":   cfg.time_decay.mood_no_interact_48h,
            "time_decay": asdict(cfg.time_decay),
            "favor_high": cfg.quantize.mid_below,
            "favor_low":  cfg.quantize.low_below,
            "event_hooks": asdict(ev),
            "feedback_limits": asdict(cfg.feedback_limits),
        }

        return {
            "state": state_for_ui,
            "config": cfg_dump,
            "decisions": decisions[:decision_limit],
            "outcomes":  outcomes[:outcome_limit],
            "persist_path": str(ps_path),
        }

    # ------------------------------------------------------------------
    # 项目总览面板的端点
    #
    # 面板是文件观测器：这里只读磁盘上的文件。data/ 的路径由 trace db 推导
    # （面板就是被 --trace-db 指到 data/ 的），配置文件由仓库根推导。
    # ------------------------------------------------------------------
    _data_dir = _resolve_data_dir(trace_db)
    _root = _project_root()

    from app.modules.console.ledger_routes import ledger_router
    app.include_router(ledger_router(_data_dir))

    @app.get("/api/memory")
    def memory():
        """长期记忆：**全部读自 sidecar**（JSON 卡片是唯一真值）。

        进程内的老记忆库（data/memory*.db / data/vectors/）已经删掉了：
        面板跟桌宠一样，只是一个 HTTP 客户端。
        """
        return _memory_payload(sidecar_url)

    @app.get("/api/memory/graph")
    def memory_graph(mode: str = "all", limit: int = MEM_NET_MAX_NODES, top_k: int = 4):
        """语义图。默认把所有超过相似度下限的连线都算出来。

        sidecar 没在跑 -> **200 + ok=False + 为什么没有**（绝不是 500）。
        """
        client = _memory_sidecar(sidecar_url, timeout=20.0)
        try:
            graph = client.graph(limit=limit, top_k=top_k, mode=mode,
                                 timeout=15.0)
        except Exception:  # noqa: BLE001
            graph = {"ok": False, "nodes": [], "edges": []}
        if not isinstance(graph, dict):
            graph = {"ok": False, "nodes": [], "edges": []}
        graph.setdefault("ok", False)
        graph.setdefault("nodes", [])
        graph.setdefault("edges", [])
        if not graph.get("ok") and not graph.get("reason"):
            graph["reason"] = (client.last_error
                               or "记忆 sidecar 没在跑（没有语义图）")
        return graph

    @app.get("/api/memory/partitions")
    def memory_partitions():
        """记忆分区（身份 / 价值 / 程序性）—— **常量块**，不在 sidecar 里。

        这三块是「设定」不是记忆卡：每轮都进 system prompt，
        所以主人得能在控制台的「网络」视图里看见它们现在是什么。
        读不到就返回 ok=False + 原因（绝不是 500）。
        """
        try:
            from app.agents.memory import memory_partitions as mp
        except Exception:  # noqa: BLE001
            return {"ok": False, "reason": "记忆分区模块不可用", "blocks": []}
        spec = (
            ("identity", mp.IDENTITY_HEADER, mp.load_identity,
             "data/identity.json"),
            ("values", mp.VALUES_HEADER, mp.load_values,
             "data/values.json"),
            ("procedures", mp.PROCEDURES_HEADER, mp.load_procedures,
             "data/procedures.json"),
        )
        blocks = []
        for key, header, loader, path in spec:
            try:
                items = loader() or []
            except Exception:  # noqa: BLE001
                items = []
            if key == "values":
                # 层级给中文名（底线 / 偏好 / 风格）—— 界面上别甩英文 key
                labels = getattr(mp, "VALUE_LEVEL_LABELS", {})
                items = [dict(it, level_label=labels.get(str(it.get("level") or ""),
                                                    str(it.get("level") or "")))
                         for it in items]
            blocks.append({"key": key, "header": header, "path": path,
                           "count": len(items), "items": items})
        return {"ok": True, "blocks": blocks,
                "note": "常量块：每轮进 system prompt，改文件即生效"}

    @app.get("/api/memory/sleep")
    def memory_sleep():
        """睡觉面板：定时设置 + 这一觉的计划 + 上次的结果。"""
        try:
            plan = _sleep_service.plan()
        except Exception:  # noqa: BLE001
            plan = {"ok": False}
        if not isinstance(plan, dict):
            plan = {"ok": False}
        if plan.get("ok") is False and not plan.get("reason"):
            plan["reason"] = "记忆 sidecar 没在跑（算不出这一觉的计划）"
        try:
            state = _sleep_service.state()
        except Exception:  # noqa: BLE001
            state = {}
        return {"ok": True, "state": state, "plan": plan}

    @app.post("/api/memory/sleep/schedule")
    def memory_sleep_schedule(payload: Optional[dict] = None):
        """改定时睡觉的设置（enabled / time）。"""
        payload = payload or {}
        try:
            state = _sleep_service.set_schedule(
                enabled=payload.get("enabled"), time=payload.get("time"))
        except Exception as e:  # noqa: BLE001 - 面板不许因为这个 500
            return {"ok": False, "error": "改定时睡觉的设置失败：%s" % e,
                    "state": {}}
        return {"ok": True, "state": state}

    @app.post("/api/memory/sleep/run")
    def memory_sleep_run(payload: Optional[dict] = None):
        """现在睡一觉：模型写摘要 → sidecar 归组 / 模糊 / 遗忘。"""
        payload = payload or {}
        try:
            return _sleep_service.run(dry_run=bool(payload.get("dry_run")),
                                      trigger="manual")
        except Exception as e:  # noqa: BLE001 - 面板不许因为这个 500
            return {"ok": False, "error": "睡觉失败：%s" % e}

    @app.get("/api/tools")
    def tools():
        """工具 Tab：工具清单（数量动态）+ 风险/解锁等级 + 执行期白名单 + 调用统计 + 对账。"""
        return _tool_inventory(trace_db)

    @app.get("/api/reconciliation")
    def reconciliation():
        """工具 Tab：文档 <-> 注册表的对账差异（复用 check_tool_docs.py）。"""
        return _reconciliation_summary(_reconciliation_result())

    # -- 设置（走桌宠进程的控制端口） ------------------------------------
    @app.get("/api/settings")
    def settings_overview():
        """设置 Tab：设置项清单 + 当前值 + 桌宠是否连上。"""
        client = _pet_control(_control_url)
        return {
            "ok": True,
            "connected": bool(client.base_url) and bool(client.health().get("ok")),
            "controlUrl": client.base_url,
            "schema": client.schema().get("schema") or [],
            "values": client.settings().get("values") or {},
            "appearance": _illustration_thumbnails(_live2d_model_state(
                client.appearance().get("appearance") or {}), _root),
            "avatars": client.avatars().get("avatars") or [],
        }

    @app.post("/api/settings")
    def settings_update(payload: Optional[dict] = None):
        """设置 Tab：改设置（桌宠上立即生效）。"""
        payload = payload or {}
        changes = payload.get("changes")
        if not isinstance(changes, dict):
            changes = {k: v for k, v in payload.items() if k != "ok"}
        return _pet_control(_control_url).update_settings(changes)

    @app.get("/api/settings/secret")
    def settings_secret(key: str = ""):
        """设置 Tab：读某个密钥项的原值（主人点「小眼睛」时才问）。

        平时接口只给掩码；这里按需给原值，且只认设置清单里的 secret 项。
        """
        key = str(key or "")
        if not key:
            raise HTTPException(400, "缺少密钥项")
        result = _pet_control(_control_url).secret(key)
        if not result.get("ok"):
            return {"ok": False, "key": key, "value": "",
                    "error": result.get("error") or "桌宠未连接"}
        return {"ok": True, "key": key, "value": result.get("value") or ""}

    @app.get("/api/config/secret")
    def config_secret(section: str = "", field: str = ""):
        """配置 Tab：读 config.yaml 里某个密钥字段的原值。

        只开放 _CONFIG_EDITABLE 里标成 secret 的字段（多模态 Key / Tavily Key），
        别的字段一律 400 —— 别把这个口子开成任意读文件。
        """
        section = str(section or "")
        field = str(field or "")
        spec = _CONFIG_EDITABLE.get(section) or {}
        kind = (spec.get(field) or ("", ""))[0]
        if kind != "secret":
            raise HTTPException(400, "该字段不是密钥")
        path = _root / "config.yaml"
        value = ""
        if path.is_file():
            try:
                import yaml
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                value = str(((data.get(section) or {}) or {}).get(field) or "")
            except Exception as exc:  # noqa: BLE001 - 读不到就说读不到
                return {"ok": False, "key": f"{section}.{field}", "value": "",
                        "error": "读 config.yaml 失败：%s" % exc}
        return {"ok": True, "key": f"{section}.{field}", "value": value}

    @app.get("/api/mobile/network")
    def mobile_network():
        from app.modules.mobile.network import check_network
        return check_network()

    @app.post("/api/settings/action")
    def settings_action(payload: Optional[dict] = None):
        """设置 Tab：运行时动作（换 Live2D 外观 / 试听语音 / 换头像）。"""
        payload = payload or {}
        action = str(payload.get("action") or "")
        if action == "dev_state":
            raise HTTPException(403, "请通过诊断与维护中的状态修改入口操作")
        params = payload.get("params")
        if not isinstance(params, dict):
            params = {k: v for k, v in payload.items() if k != "action"}
        return _pet_control(_control_url).action(action, **params)

    from app.modules.appearance.router import register_avatar_routes
    register_avatar_routes(app, _root, lambda: _pet_control(_control_url))

    @app.get("/api/config")
    def config_overview():
        """配置 Tab：生效的模型/base_url/温度/max_tokens + 解锁表 + 可编辑段。

        API key 永远不返回原值 —— 只有 configured / length / valid。
        """
        return _effective_config(_root)

    @app.put("/api/config")
    def config_update(payload: Optional[dict] = None):
        """配置 Tab：把「可编辑段」merge 写回 config.yaml（不整份重写）。

        只收 _CONFIG_EDITABLE 白名单字段；密钥留空不改，响应不回显密钥。
        返回新的生效配置 + applied / rejected / restart 清单。
        """
        with _CONFIG_WRITE_LOCK:
            try:
                sections, applied, rejected, restart = _apply_config_update(payload)
                backup = None
                if sections:
                    from app.core.persistence.recovery import backup_file
                    backup = backup_file(_root / "config.yaml")
                    from app.core.configuration.config import save_config_sections
                    save_config_sections(_root / "config.yaml", sections)
                return {
                    "ok": not rejected,
                    "recovery": backup.name if backup else "",
                    "revision": hashlib.sha256((_root / "config.yaml").read_bytes()).hexdigest(),
                    "applied": applied,
                    "rejected": rejected,
                    "restart": restart,
                    "config": _effective_config(_root),
                }
            except Exception as e:  # noqa: BLE001 - 面板不许因为这个 500
                return {"ok": False, "error": str(e), "applied": [], "rejected": [], "restart": []}

    @app.post("/api/config/restore")
    def config_restore(payload: dict):
        with _CONFIG_WRITE_LOCK:
            from app.core.persistence.recovery import restore_file
            path = _root / "config.yaml"
            try:
                if hashlib.sha256(path.read_bytes()).hexdigest() != payload.get("revision"):
                    return {"ok": False, "error": "配置已再次修改，请检查后手动恢复备份。"}
                restore_file(path, str(payload.get("recovery") or ""))
                return {"ok": True, "config": _effective_config(_root)}
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}

    @app.get("/api/state")
    def state():
        """状态 Tab：桌宠状态 + 工具解锁进度。"""
        return _pet_status(_data_dir)

    @app.get("/api/voice")
    def voice():
        """语音 Tab：本机音色 / 情绪参考 / TTS 与 RVC 服务状态。

        语音服务不可达时**如实说不可达**（200 + ok=false），绝不 500。
        """
        return _voice_payload()

    @app.get("/api/diagnostics")
    def diagnostics():
        from app.modules.console.diagnostics import startup_diagnostics
        return startup_diagnostics(_effective_config(_root), _voice_payload(timeout=0.5),
                                   _sidecar_status(str(sidecar_url or "")))

    @app.get("/api/health")
    def health():
        """健康与维护 Tab：429 限流 / 崩溃 / 账本污染 / data/ 文件体检。"""
        payload = _health_report(_data_dir, trace_db)
        # 记忆 sidecar 的两个索引（向量 / BM25 + 精排）现在归 sidecar 自己管，
        # 面板只读它 /health + /stats 报出来的状态 ——
        # 不再有「本进程的向量索引」这回事（那个模块已经删了）。
        # 健康 Tab 只要 sidecar 的状态，不要语义图 —— /graph 是一次全量
        # PCA 投影（sidecar 慢的时候能卡十几秒），不该拖住健康检查。
        mem = _memory_payload(sidecar_url, with_graph=False)
        payload["memory_sidecar"] = mem.get("sidecar") or {}
        payload["memory_stats"] = mem.get("stats") or {}
        return payload

    @app.get("/api/overview")
    def overview(runs_only: bool = False):
        """会话页只需前四项，完整概览仍保留八项和原有字段。"""
        stats = _recorder.stats()
        run_cards = [
            {"label": "总会话数", "value": stats.get("total_runs", 0)},
            {"label": "成功率",
             "value": str(round(float(stats.get("success_rate") or 0) * 100)) + "%"},
            {"label": "工具调用次数", "value": stats.get("total_tool_calls", 0)},
            {"label": "平均步骤", "value": stats.get("avg_steps", 0)},
        ]
        if runs_only:
            return {"stats": stats, "cards": run_cards}
        tokens = _token_summary(_data_dir)
        # 概览只报记忆的条数/连通性，不要语义图（同上：别拖住概览）
        mem = _memory_payload(sidecar_url, with_graph=False)
        inv = _tool_inventory(trace_db)
        return {
            "stats": stats,
            "tokens": tokens,
            "memory": {
                "count": mem.get("count", 0),
                "url": mem.get("url", ""),
                "reachable": bool(mem.get("ok")),
            },
            "tools": {
                "count": inv.get("count", 0),
                "builtin_count": inv.get("builtin_count", 0),
                "mcp_count": inv.get("mcp_count", 0),
                "reconciliation_errors":
                    inv.get("reconciliation", {}).get("error_count", 0),
            },
            "cards": run_cards + [
                {"label": "平均耗时",
                 "value": round(float(stats.get("avg_duration") or 0), 1)},
                {"label": "累计 token", "value": tokens.get("total_tokens", 0)},
                {"label": "累计花费",
                 "value": (tokens.get("cost") or {}).get("amount", 0.0),
                 "currency": (tokens.get("cost") or {}).get("currency")
                             or COST_CURRENCY,
                 "symbol": (tokens.get("cost") or {}).get("symbol")
                           or COST_SYMBOL,
                 "estimated": bool((tokens.get("cost") or {}).get("estimated"))},
                {"label": "缓存命中率",
                 "value": str(round(float(tokens.get("cache_hit_rate") or 0) * 100))
                          + "%"},
            ],
        }

    # ------------------------------------------------------------------
    # 危险操作：POST + 维护模式开关 + 显式确认 + 每次先自动备份 data/
    #
    # 三道闸门（缺一不可）：
    # maintenance=1 —— 面板默认是只读的，这个开关要显式打开；
    # confirm=<操作名> —— 前端二次确认，防误触；
    # 每个操作动手之前先自动备份 data/。
    # 没有备份就不许动 data/ 里的任何东西；备份只复制，不删。
    # ------------------------------------------------------------------
    def _require_maintenance(maintenance: int, confirm: str, token: str):
        if not maintenance:
            raise HTTPException(
                403, "维护模式未开启（加 ?maintenance=1）；面板默认是只读的")
        if confirm != token:
            raise HTTPException(
                400, f"需要二次确认：?confirm={token}")

    def _do_backup(include_checkpoints: bool = False) -> dict:
        return _backup_data_dir(_data_dir, _backup_stamp(),
                                include_checkpoints=include_checkpoints)

    @app.get("/api/maintenance/state")
    def maintenance_state_read():
        result = _pet_control(_control_url).action("dev_state_read")
        if not result.get("ok"):
            raise HTTPException(503, result.get("error") or "桌宠未连接")
        return result

    @app.post("/api/maintenance/state")
    def maintenance_state_update(payload: Optional[dict] = None,
                                 maintenance: int = 0, confirm: str = ""):
        _require_maintenance(maintenance, confirm, "edit-state")
        payload = payload or {}
        result = _pet_control(_control_url).action(
            "dev_state", snapshot=payload.get("changes"),
            version=payload.get("version"), confirm="edit-state")
        if not result.get("ok"):
            raise HTTPException(409, result.get("error") or "状态修改失败")
        _DANGEROUS_OPS_LOG["state"] = {"op": "状态修改", "at": time.time(),
                                      "note": "已通过桌宠主进程修改并保存状态"}
        return result

    @app.post("/api/maintenance/backup")
    def maintenance_backup(maintenance: int = 0, confirm: str = "",
                          include_checkpoints: bool = False):
        """全量备份 data/（打包 *.db + *.jsonl + *.txt 到 data/backups/<时间戳>/）。

        默认**不含** langchain_checkpoints.db（~289MB 运行时状态，应用自己会 prune）——
        要把它一起打包，显式加 ?include_checkpoints=1。
        响应里报归档路径、大小、文件名单，以及 checkpoint 库到底进没进包。
        """
        _require_maintenance(maintenance, confirm, "backup")
        result = _do_backup(include_checkpoints=bool(include_checkpoints))
        if not result.get("ok"):
            raise HTTPException(500, f"备份失败：{result.get('error')}")
        _remember_dangerous_op("backup", {"op": "backup", "backup": result})
        return {"op": "backup", "backup": result,
                "backup_archive": result.get("archive"),
                "backup_bytes": result.get("bytes"),
                "backup_files": result.get("files"),
                "checkpoints": result.get("checkpoints"),
                "note": "只复制，不删 data/ 里的任何东西"}

    @app.post("/api/maintenance/reset-ledger")
    def maintenance_reset_ledger(maintenance: int = 0, confirm: str = ""):
        """重置 token 账本（先备份；旧账本内容保留在备份目录里，不删）。

        备份**只打包它要清空的那一个账本文件** —— 原来是把整个 data/
        打成 zip（里面混着 289MB 的 checkpoint 库），这里收窄到操作真正动的文件。
        """
        _require_maintenance(maintenance, confirm, "reset-ledger")
        ledger = _data_dir / "token-usage.jsonl"
        backup = _backup_files(_data_dir, _backup_stamp(),
                               [ledger.name], "ledger")
        if not backup.get("ok"):
            raise HTTPException(500, f"备份失败，拒绝继续：{backup.get('error')}")
        before = 0
        archived = None
        if ledger.is_file():
            try:
                before = len(_ledger_rows(ledger))
            except Exception:
                before = 0
            archived = str(Path(backup["dir"]) / "token-usage.jsonl")
            try:
                shutil.copy2(ledger, archived)
            except OSError as e:
                raise HTTPException(500, f"归档旧账本失败：{e}")
            try:
                ledger.write_text("", encoding="utf-8")
            except OSError as e:
                raise HTTPException(500, f"清空账本失败：{e}")
        result = {"op": "reset-ledger", "backup": backup,
                  "backup_archive": backup.get("archive"),
                  "backup_bytes": backup.get("bytes"),
                  "backup_files": backup.get("files"),
                  "rows_before": before, "rows_after": 0,
                  "archived_to": archived,
                  "note": ("只备份了 %s（这次操作真正会动的文件）；"
                           "旧账本的完整内容保留在备份目录里（没有删除）"
                           % ledger.name)}
        _remember_dangerous_op("reset-ledger", result)
        return result

    @app.post("/api/maintenance/reconciliation")
    def maintenance_reconciliation(maintenance: int = 0, confirm: str = ""):
        """重跑工具对账（复用 scripts/check_tool_docs.py），结果贴回面板。

        对账**只读**注册表与文档，一个字节都不写进 data/ → **不需要备份**。
        原来这里照样把整个 data/ 打成 zip（289MB），纯属白干。
        """
        _require_maintenance(maintenance, confirm, "rerun-reconciliation")
        backup = _backup_noop("对账只读注册表与文档，不写 data/ 里的任何文件"
                              " → 本次操作无需备份（没有产生任何归档）")
        summary = _reconciliation_summary(_reconciliation_result(force=True))
        _tools_cache.pop("inventory", None)
        result = {"op": "rerun-reconciliation", "backup": backup,
                  "backup_archive": backup.get("archive"),
                  "backup_bytes": backup.get("bytes"),
                  "backup_files": backup.get("files"),
                  "reconciliation": summary,
                  "note": "对账只读注册表与文档，不改任何数据文件"
                          "（本次无需备份，也没有产生归档）"}
        _remember_dangerous_op("rerun-reconciliation", result)
        return result

    @app.post("/api/maintenance/rebuild-vector-index")
    def maintenance_rebuild_index(maintenance: int = 0, confirm: str = ""):
        """让**记忆 sidecar 自己**重建两个索引（POST /rebuild）。

        真值永远是 JSON 卡片（sidecar 的 cards.json）—— 重建只是把 Chroma
        向量索引和 BM25 索引按卡片重新算一遍，**一张卡片都不会动**，
        所以这里不需要备份（以前要备份的是本地 sqlite + data/vectors/，
        那两个东西已经没了）。

        三道闸门不变：POST + maintenance=1 + confirm=rebuild-vector-index。
        """
        _require_maintenance(maintenance, confirm, "rebuild-vector-index")
        client = _memory_sidecar(sidecar_url, timeout=60.0)
        rebuilt = client.rebuild() or {}
        ok = bool(rebuilt) and not (rebuilt.get("errors") or [])
        result = {
            "op": "rebuild-vector-index",
            "ok": ok,
            "url": client.base_url,
            "rebuilt": rebuilt,
            "error": "" if rebuilt else (client.last_error or "sidecar 没在跑"),
            "note": ("索引由 sidecar 从 JSON 卡片重建（向量腿 + BM25 腿）；"
                     "卡片本身没动过，所以这次没有备份步骤"),
        }
        _remember_dangerous_op("rebuild-vector-index", result)
        return result

    @app.get("/api/maintenance/status")
    def maintenance_status():
        """最近一次危险操作的结果（面板用它显示"刚才做了什么"）。"""
        return {"maintenance_required": True,
                "operations": [
                    {"name": "state", "confirm": "edit-state", "method": "POST",
                     "endpoint": "/api/maintenance/state"},
                    {"name": "backup", "confirm": "backup",
                     "method": "POST", "endpoint": "/api/maintenance/backup"},
                    {"name": "reset-ledger", "confirm": "reset-ledger",
                     "method": "POST",
                     "endpoint": "/api/maintenance/reset-ledger"},
                    {"name": "rerun-reconciliation",
                     "confirm": "rerun-reconciliation", "method": "POST",
                     "endpoint": "/api/maintenance/reconciliation"},
                    {"name": "rebuild-vector-index",
                     "confirm": "rebuild-vector-index", "method": "POST",
                     "endpoint": "/api/maintenance/rebuild-vector-index"},
                ],
                "last_results": list(_DANGEROUS_OPS_LOG.values()),
                "backups_dir": str(_data_dir / "backups")}

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--trace-db", default="data/traces.db")
    parser.add_argument("--sidecar-url", default="",
                        help="记忆 sidecar 地址（默认 http://127.0.0.1:8788）")
    parser.add_argument("--pet-control-url", default="",
                        help="桌宠进程的控制端口（设置 Tab 靠它实时驱动桌宠）")
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    from app.core.network.local_http import validate_local_bind
    validate_local_bind(args.host)

    # 默认在当前目录的 data/ 下找
    trace_db = Path(args.trace_db)
    if not trace_db.is_absolute():
        trace_db = Path.cwd() / trace_db
    app = create_app(trace_db, args.sidecar_url or None,
                     args.pet_control_url or None)
    try:
        import uvicorn
    except ImportError:
        raise RuntimeError("需要 uvicorn：pip install uvicorn")

    from app.core.logging import configure_logging
    configure_logging(_project_root(), "dashboard")
    log.info("控制台启动 http://%s:%s", args.host, args.port)
    log.info("执行记录：%s", trace_db)
    log.info("记忆服务：%s", args.sidecar_url or "127.0.0.1:8788")
    log.info("桌宠控制：%s", args.pet_control_url or "未连接")
    uvicorn.run(app, host=args.host, port=args.port, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
