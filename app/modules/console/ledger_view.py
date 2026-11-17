"""Token ledger aggregation for dashboard views."""
import json
from pathlib import Path
from typing import Optional

COST_CURRENCY = "CNY"

COST_SYMBOL = "¥"

COST_TABLE_LABEL = "MiniMax 国产平台官方价（api.minimaxi.com）"

_PLACEHOLDER_PRICE_CNY_PER_MILLION = {
    "input": 2.10,
    "output": 8.40,
    "cache_hit": 0.42,
    "cache_write": 2.10,
}

_LEDGER_BUCKETS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_hit_tokens",
    "cache_miss_tokens",
    "cache_write_tokens",
)


def _ledger_rows(path: Path) -> list:
    """读 token 台账 JSONL。

    自己解析而不是 import 台账模块：面板是文件观测器，而且台账模块正在被别的
    agent 改（key 加了 step），面板不能被那次改动带崩 —— 这里只认 6 个桶字段，
    多余字段一律忽略。
    """
    rows = []
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    except OSError:
        return []
    return rows


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _hit_rate(hit: int, miss: int) -> float:
    """缓存命中率 = 命中 / (命中 + 未命中)。跟台账模块同一口径。"""
    denom = hit + miss
    return round(hit / denom, 4) if denom else 0.0


def _load_model_prices():
    """模型价格来源：app/agents/llm/model_prices.py。

    拿不到就返回 None —— 面板退回占位价目表，金额一律标 estimated=true。
    落地之后：只要它提供 estimate_cost(buckets, model=..., table=...) -> dict，
    面板会自动改用它的结果（这里不用再改）。
    """
    try:
        from app.agents.llm import model_prices
    except Exception:  # noqa: BLE001
        return None
    fn = getattr(model_prices, "estimate_cost", None)
    return fn if callable(fn) else None


def _price_table():
    """本项目实际用的价目表：**人民币**（MiniMax 国产平台）。

    app/agents/llm/model_prices.py 里现在有两张表：
      - DEFAULT_PRICE_TABLE：美元（国际站）
      - CNY_PRICE_TABLE：人民币（国产平台）—— 本项目实际调的就是它
    一张表一个币种，面板只报人民币，绝不把两种币种加进同一个总数。
    """
    try:
        from app.agents.llm import model_prices
    except Exception:  # noqa: BLE001
        return None
    tbl = getattr(model_prices, "CNY_PRICE_TABLE", None)
    return tbl if isinstance(tbl, dict) and tbl else None


def _cost_at_ms(ts) -> float:
    """台账时间戳 -> 毫秒（台账存的是秒；有些行是毫秒）。"""
    try:
        v = float(ts or 0)
    except (TypeError, ValueError):
        return 0.0
    if v <= 0:
        return 0.0
    return v * 1000.0 if v < 1e11 else v


def _estimate_cost(buckets: dict, model: Optional[str] = None,
                   at: Optional[float] = None) -> dict:
    """按价目表算钱（**人民币**）。

    估算标记是诚实的：
      - 传了 model 且价目表里查得到 -> estimated=False（这是准数）；
      - 模型不在表里 / 压根没传模型 -> estimated=True
        （拿兜底价去猜，天然是估的，不能当账单）。

    以前这里只调 estimate_cost(buckets) 不带模型名 -> 面板**每一行**都标
    「估算」，连价格已知的 MiniMax-M3 也是 —— 那是假的诚实。
    """
    price = _PLACEHOLDER_PRICE_CNY_PER_MILLION
    hit = _int(buckets.get("cache_hit_tokens"))
    miss = _int(buckets.get("cache_miss_tokens"))
    write = _int(buckets.get("cache_write_tokens"))
    prompt = _int(buckets.get("prompt_tokens"))
    completion = _int(buckets.get("completion_tokens"))
    uncached = max(0, prompt - hit - miss)
    cny = (hit * price["cache_hit"] + miss * price["input"]
           + uncached * price["input"] + write * price["cache_write"]
           + completion * price["output"]) / 1000000.0
    out = {
        "amount": round(cny, 8),
        "currency": COST_CURRENCY,
        "symbol": COST_SYMBOL,
        "estimated": True,
        "price_source": "placeholder",
        "price_table": COST_TABLE_LABEL,
        "rates_per_million": dict(price),
        "note": ("真实价目表（app/agents/llm/model_prices.py）没加载上，"
                 "这里的金额是占位价目表算出的估算值"),
    }
    real = _load_model_prices()
    if real is not None:
        got = None
        kwargs = {"model": model or None}
        if at:
            kwargs["at"] = float(at)
        tbl = _price_table()
        if tbl is not None:
            kwargs["table"] = tbl
        try:
            got = real(dict(buckets or {}), **kwargs)
        except TypeError:
            # 价目表模块的签名变了（老版本没有 model/table 参数）—— 退回最老口径
            try:
                got = real(dict(buckets or {}))
            except Exception:  # noqa: BLE001
                got = None
        except Exception:  # noqa: BLE001
            got = None
        if isinstance(got, dict) and got.get("amount") is not None:
            out.update({k: v for k, v in got.items() if k != "note"})
            out["amount"] = round(float(got.get("amount") or 0.0), 8)
            out["currency"] = str(got.get("currency") or COST_CURRENCY)
            out["symbol"] = str(got.get("symbol") or COST_SYMBOL)
            out["estimated"] = bool(got.get("estimated"))
            out["price_source"] = got.get("price_source") or "model_prices"
            out["price_table"] = COST_TABLE_LABEL
            out["note"] = "金额来自 app/agents/llm/model_prices.py"
    if model:
        out["model"] = str(model)
    return out


def _new_cost_bucket() -> dict:
    """一个待累加的金额桶（金额 + 币种 + 是否含估算成分）。"""
    return {"amount": 0.0, "currency": "", "symbol": "",
            "estimated": False, "price_source": "", "price_table": COST_TABLE_LABEL,
            "rates_per_million": {}, "tier": "", "models": []}


def _cost_accumulate(dst: dict, src: dict) -> dict:
    """把一行的金额并进某个汇总（**只允许同币种相加**）。"""
    if not isinstance(src, dict) or src.get("amount") is None:
        return dst
    cur = str(src.get("currency") or "")
    if cur and dst.get("currency") and cur != dst["currency"]:
        # 币种对不上 —— 宁可少算也不能把两种币种混进一个总数
        dst["estimated"] = True
        dst["note"] = "有行的币种与汇总不一致，已排除（不混币种）"
        return dst
    dst["amount"] = round(float(dst.get("amount") or 0.0)
                          + float(src.get("amount") or 0.0), 8)
    if cur:
        dst["currency"] = cur
    if src.get("symbol"):
        dst["symbol"] = src["symbol"]
    if src.get("estimated"):
        dst["estimated"] = True
    model = str(src.get("model") or "")
    if model and model not in dst["models"]:
        dst["models"].append(model)
    if src.get("rates_per_million"):
        dst["rates_per_million"] = src["rates_per_million"]
    if src.get("tier"):
        dst["tier"] = src["tier"]
    return dst


def _cost_finish(dst: dict) -> dict:
    """汇总完成：把用到的模型清单写进 price_source（面板要能看出按谁的价格算的）。"""
    models = dst.get("models") or []
    dst["price_source"] = ("、".join(models) if models
                           else (dst.get("price_source") or "unknown"))
    dst.pop("models", None)
    return dst


def _aggregate_ledger(rows: list) -> dict:
    """把台账行聚合成总量 + 按 model/backend/session 的拆分。

    台账可能含 kind=aggregate 的聚合行（压实后的老样本），这种行自带 n 字段，
    代表 n 条请求；bucket 数字已经是这些请求的合计，所以不再乘 n。
    """
    totals = {b: 0 for b in _LEDGER_BUCKETS}
    requests = 0
    sessions = set()
    by_model: dict = {}
    by_backend: dict = {}
    by_session: dict = {}
    total_cost = _new_cost_bucket()
    for row in rows:
        kind = str(row.get("kind") or "request")
        n = _int(row.get("n")) if kind == "aggregate" else 1
        requests += n
        sid = str(row.get("session_id") or "")
        if sid:
            sessions.add(sid)
        model = str(row.get("model") or "unknown")
        backend = str(row.get("backend") or "unknown")
        buckets = {b: _int(row.get(b)) for b in _LEDGER_BUCKETS}
        for b, v in buckets.items():
            totals[b] += v
        # 金额**逐行**算：每一行都知道自己是哪个模型 -> 估算标记才诚实
        # （汇总之后再算就只能拿兜底价猜，整张表都会变成「估算」）。
        row_cost = _estimate_cost(buckets, model=model,
                                  at=_cost_at_ms(row.get("ts")))
        for table, key in ((by_model, model), (by_backend, backend),
                           (by_session, sid)):
            rec = table.setdefault(key, {
                "requests": 0, "total_tokens": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "cache_hit_tokens": 0,
                "cache_miss_tokens": 0, "cache_hit_rate": 0.0, "last_ts": 0.0,
                "_cost": _new_cost_bucket(),
            })
            rec["requests"] += n
            for b, v in buckets.items():
                rec[b] = rec.get(b, 0) + v
            rec["last_ts"] = max(_float(rec.get("last_ts")),
                                 _float(row.get("ts")))
            _cost_accumulate(rec["_cost"], row_cost)
        _cost_accumulate(total_cost, row_cost)
    for rec in (list(by_model.values()) + list(by_backend.values())
                + list(by_session.values())):
        rec["cache_hit_rate"] = _hit_rate(_int(rec.get("cache_hit_tokens")),
                                          _int(rec.get("cache_miss_tokens")))
        rec["cost"] = _cost_finish(rec.pop("_cost"))
    totals["cache_hit_rate"] = _hit_rate(totals["cache_hit_tokens"],
                                         totals["cache_miss_tokens"])
    totals["requests"] = requests
    totals["sessions"] = len(sessions)
    totals["avg_tokens_per_turn"] = (round(totals["total_tokens"] / requests, 2)
                                      if requests else 0.0)
    totals["cost"] = _cost_finish(total_cost)
    totals["by_model"] = by_model
    totals["by_backend"] = by_backend
    totals["by_session"] = by_session
    return totals


def _token_summary(data_dir: Path) -> dict:
    """成本 Tab 的汇总：累计 token / 缓存命中率 / 每轮平均 / 按 session 拆分。"""
    path = data_dir / "token-usage.jsonl"
    out = {
        "source": str(path), "available": False,
        "requests": 0, "sessions": 0, "prompt_tokens": 0,
        "completion_tokens": 0, "total_tokens": 0, "cache_hit_tokens": 0,
        "cache_miss_tokens": 0, "cache_write_tokens": 0,
        "cache_hit_rate": 0.0, "avg_tokens_per_turn": 0.0,
        "by_model": {}, "by_backend": {}, "by_session": {},
        "cost": _estimate_cost({}), "error": None,
    }
    if not path.is_file():
        out["error"] = "token-usage.jsonl 不存在"
        return out
    rows = _ledger_rows(path)
    if not rows:
        out["error"] = "token-usage.jsonl 是空的"
        return out
    out["available"] = True
    out.update(_aggregate_ledger(rows))
    return out


def _token_series(data_dir: Path, bucket_ms: int) -> dict:
    """按时间桶聚合的 token 曲线（成本 Tab 的折线）。"""
    path = data_dir / "token-usage.jsonl"
    out = {"source": str(path), "bucket_ms": bucket_ms, "items": [],
           "error": None}
    if not path.is_file():
        out["error"] = "token-usage.jsonl 不存在"
        return out
    ms = max(1000, _int(bucket_ms) or 60000)
    buckets: dict = {}
    for row in _ledger_rows(path):
        ts = _float(row.get("ts"))
        key = int(ts * 1000 // ms) * (ms // 1000)  # ts是秒、ms是毫秒，先统一到毫秒再对齐，结果存回秒
        slot = buckets.setdefault(key, {
            "ts": key, "requests": 0, "prompt_tokens": 0,
            "completion_tokens": 0, "total_tokens": 0,
            "cache_hit_tokens": 0, "cache_miss_tokens": 0,
            "cache_write_tokens": 0, "_cost": _new_cost_bucket(),
            "_models": {},
        })
        slot["requests"] += 1
        for b in _LEDGER_BUCKETS:
            slot[b] += _int(row.get(b))
        model = str(row.get("model") or "unknown")
        # 一个时间桶里的行可能来自不同模型 -> 逐行算再累加
        _cost_accumulate(slot["_cost"], _estimate_cost(
            {b: _int(row.get(b)) for b in _LEDGER_BUCKETS},
            model=model,
            at=_cost_at_ms(row.get("ts"))))
        m = slot["_models"].setdefault(model, {
            "requests": 0, "prompt_tokens": 0, "completion_tokens": 0,
            "total_tokens": 0, "cache_hit_tokens": 0,
            "cache_miss_tokens": 0, "cache_write_tokens": 0,
            "_cost": _new_cost_bucket(),
        })
        m["requests"] += 1
        for b in _LEDGER_BUCKETS:
            m[b] += _int(row.get(b))
        _cost_accumulate(m["_cost"], _estimate_cost(
            {b: _int(row.get(b)) for b in _LEDGER_BUCKETS},
            model=model,
            at=_cost_at_ms(row.get("ts"))))
    items = []
    for key in sorted(buckets):
        slot = buckets[key]
        slot["cache_hit_rate"] = _hit_rate(slot["cache_hit_tokens"],
                                           slot["cache_miss_tokens"])
        slot["cost"] = _cost_finish(slot.pop("_cost"))
        models = {}
        for mn, mv in slot.pop("_models").items():
            mv["cache_hit_rate"] = _hit_rate(mv["cache_hit_tokens"],
                                             mv["cache_miss_tokens"])
            mv["cost"] = _cost_finish(mv.pop("_cost"))
            models[mn] = mv
        slot["models"] = models
        items.append(slot)
    out["items"] = items
    return out


def _token_turns(data_dir: Path, session_id: Optional[str], limit: int) -> dict:
    """逐请求明细（哪一轮最贵就靠它）。"""
    path = data_dir / "token-usage.jsonl"
    out = {"source": str(path), "session_id": session_id, "items": [],
           "error": None}
    if not path.is_file():
        out["error"] = "token-usage.jsonl 不存在"
        return out
    rows = _ledger_rows(path)
    if session_id:
        rows = [r for r in rows if str(r.get("session_id") or "") == session_id]
    rows.sort(key=lambda r: _float(r.get("ts")))
    cap = max(1, min(_int(limit) or 200, 2000))
    rows = rows[-cap:]
    items = []
    for row in rows:
        item = {b: _int(row.get(b)) for b in _LEDGER_BUCKETS}
        item["ts"] = _float(row.get("ts"))
        item["session_id"] = str(row.get("session_id") or "")
        item["request_index"] = _int(row.get("request_index"))
        item["backend"] = str(row.get("backend") or "")
        item["model"] = str(row.get("model") or "")
        item["retry"] = _int(row.get("retry"))
        item["cache_hit_rate"] = _hit_rate(item["cache_hit_tokens"],
                                           item["cache_miss_tokens"])
        # 逐请求：这一行知道自己是哪个模型 -> 估算标记才诚实
        item["cost"] = _estimate_cost(item, model=item["model"] or None,
                                      at=_cost_at_ms(item["ts"]))
        items.append(item)
    out["items"] = items
    return out
