# -*- coding: utf-8 -*-
"""记忆 sidecar 的 HTTP 服务层（标准库 http.server，不引入 FastAPI / uvicorn）。

端点
----
GET  /health    -> {ok, cards, models: {embed, rerank}, degraded, ...}
GET  /list      -> {ok, cards: [...], count, total}（重要度 desc → 新近 desc）
GET  /stats     -> 卡数 / 索引状态 / 降级原因
GET  /graph     -> {ok, nodes, edges, mode}（语义图；?mode=all 出全部连线）
GET  /sleep/plan-> {ok, clusters, blur, forget, counts}（睡觉计划，只算不做）
POST /search    -> {ok, results: [...], path, degraded[, gate][, modelPending][, error]}
POST /upsert    -> {ok, upserted}
POST /edit-text -> {ok, changed}
POST /delete    -> {ok, deleted}
POST /supersede -> {ok, upserted}
POST /rebuild   -> {ok, rebuilt: {vector, bm25, errors}}
POST /sleep/apply -> {ok, merged, blurred, forgotten, newCards}

约定：/search **永远**返回 200 + 可解析的 JSON。哪怕两条粗排腿全挂，
也是 {ok: false, results: [], error: "..."} —— 调用方不需要为 500 写分支。
"""
import json
import logging
import signal
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

from app.core.network.local_http import (local_request_error, BoundedHTTPServer,
                                 LocalRequestHandler, validate_local_bind)

from .store import LIST_DEFAULT_LIMIT, MemoryStore, prewarm_imports

log = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8788
MAX_BODY_BYTES = 8 * 1024 * 1024


def _endpoints():
    return {
        "GET /health": "健康状态（卡数 / 模型是否就绪 / 是否降级）",
        "GET /list": "列卡片：?kind=&limit=（重要度 desc → 新近 desc）",
        "GET /stats": "详细统计（卡数、索引、降级原因）",
        "GET /graph": "语义图：?limit=&top_k=&mode=all（全部连线）",
        "GET /sleep/plan": "算一遍睡觉要做什么（归组 / 模糊 / 遗忘）",
        "POST /search": "检索：{query, top_k, mood?, kind?}",
        "POST /upsert": "写入：{cards: [...]}",
        "POST /edit-text": "按旧正文编辑记忆 {id, expected, text}",
        "POST /delete": "删除：{ids: [...]}",
        "POST /supersede": "更新：{oldId, card}",
        "POST /rebuild": "从 JSON 卡片重建两个索引",
        "POST /sleep/apply": "执行睡觉：{clusters: [{ids, summary}], blur?, forget?}",
    }


def make_handler(store, on_search=None, on_write=None):
    """把 store 绑到处理器上（每个 server 一份，不用模块级全局）。

    on_search: “第一次 /search”的回调（可选）。用来把**模型预热**推到
    “第一次真的需要语义检索”的时候（见 MemorySidecarServer._on_search）。

    on_write: “写完卡”的回调（可选）。写卡也把**模型预热**叫醒 + 后台补
    向量索引 —— 不然卡片只进了 cards.json（真值），向量索引一直空着，
    主人看到的就是「这条没进向量库”（见 MemorySidecarServer._on_write）。
    回调必须是**非阻塞**的：写路径要的是毫秒级，不等模型。
    """

    class MemoryHandler(LocalRequestHandler):
        server_version = "DesktopPetMemorySidecar/1.0"
        store_ = store

        # 别把每次请求都刷进 stderr（sidecar 的日志要能看）
        def log_message(self, fmt, *args):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("content-type", "application/json; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def _path(self):
            return self.path.split("?", 1)[0].rstrip("/") or "/"

        def _query(self):
            """查询参数 → {名字: 第一个值}（/list 用；解析失败就当没传）。"""
            try:
                raw = parse_qs(urlparse(self.path).query)
            except Exception:
                return {}
            return {k: v[0] for k, v in raw.items() if v}

        def _read_json(self):
            body = self.read_body(MAX_BODY_BYTES)
            if not body:
                return {}
            data = json.loads(body.decode("utf-8"))
            if isinstance(data, list):
                return {"cards": data}
            if not isinstance(data, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return data

        # -- GET --------------------------------------------------------
        def do_GET(self):
            error = local_request_error(self.headers)
            if error:
                self._json({"ok": False, "error": error}, 403)
                return
            path = self._path()
            store = self.store_
            if path in ("/health", "/healthz"):
                try:
                    body = dict(store.health())
                except Exception as e:  # 健康检查自己不能挂
                    body = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
                body["port"] = getattr(self.server, "sidecar_port", None)
                body["uptimeSec"] = round(time.time() - getattr(self.server, "started_at", time.time()), 1)
                self._json(body)
                return
            if path == "/list":
                self._handle_list()
                return
            if path == "/stats":
                try:
                    self._json({"ok": True, "stats": store.stats()})
                except Exception as e:
                    self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)
                return
            if path == "/graph":
                self._handle_graph()
                return
            if path == "/sleep/plan":
                self._handle_sleep_plan()
                return
            if path == "/":
                self._json({"ok": True, "service": "desktop-pet-memory-sidecar", "endpoints": _endpoints()})
                return
            self._json({"ok": False, "error": "not found: %s" % path}, 404)

        # -- POST -------------------------------------------------------
        def do_POST(self):
            error = local_request_error(self.headers)
            if error:
                self._json({"ok": False, "error": error}, 403)
                return
            path = self._path()
            store = self.store_
            try:
                payload = self._read_json()
            except Exception as e:
                self._json({"ok": False, "error": "请求体解析失败：%s" % e}, 400)
                return
            if path == "/search":
                self._handle_search(payload)
                return
            try:
                if path == "/upsert":
                    n = store.upsert(payload.get("cards") or [])
                    self._json({"ok": True, "upserted": n})
                    self._notify_write()
                elif path == "/edit-text":
                    changed = store.edit_text(payload.get("id"), payload.get("expected"), payload.get("text"))
                    self._json({"ok": changed, "changed": changed})
                    if changed:
                        self._notify_write()
                elif path == "/delete":
                    ids = payload.get("ids") or []
                    if isinstance(ids, str):
                        ids = [i.strip() for i in ids.split(",") if i.strip()]
                    deleted = store.delete(ids)
                    self._json({"ok": True, "deleted": deleted,
                                "recovery": getattr(store, "last_delete_recovery", "") if deleted else ""})
                    self._notify_write()
                elif path == "/restore-deleted":
                    restored = store.restore_deleted(payload.get("recovery"))
                    self._json({"ok": True, "restored": restored})
                    self._notify_write()
                elif path == "/supersede":
                    old_id = payload.get("oldId") or payload.get("old_id") or ""
                    n = store.supersede(old_id, payload.get("card") or {})
                    self._json({"ok": True, "upserted": n})
                    self._notify_write()
                elif path == "/rebuild":
                    self._json({"ok": True, "rebuilt": store.rebuild_index()})
                elif path == "/sleep/apply":
                    self._handle_sleep_apply(payload)
                else:
                    self._json({"ok": False, "error": "not found: %s" % path}, 404)
            except Exception as e:
                self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)

        # -- /list：列卡片（不检索、不加载模型） ------------------------
        def _handle_list(self):
            store = self.store_
            q = self._query()
            kind = (q.get("kind") or "").strip() or None
            try:
                limit = int(q.get("limit") or LIST_DEFAULT_LIMIT)
            except Exception:
                limit = LIST_DEFAULT_LIMIT  # 传了不是数字的 limit 也不许 500
            # 默认只列 active；?include_superseded=1（或 ?status=all）连历史卡一起列
            flag = (q.get("include_superseded") or q.get("includeSuperseded")
                    or q.get("status") or "").strip().lower()
            include_superseded = flag in ("1", "true", "yes", "on", "all", "any", "superseded")
            try:
                cards = store.list_cards(
                    kind=kind, limit=limit, include_superseded=include_superseded
                )
                total = store.count_cards(kind, include_superseded=include_superseded)
            except Exception as e:
                self._json(
                    {"ok": False, "cards": [], "count": 0, "error": "%s: %s" % (type(e).__name__, e)},
                    500,
                )
                return
            # count = 本次返回条数；total = 符合条件（kind / include_superseded）的总条数
            self._json({
                "ok": True,
                "kind": kind,
                "includeSuperseded": include_superseded,
                "cards": cards,
                "count": len(cards),
                "total": total,
            })

        # -- /graph：语义图（节点 = 记忆卡，边 = 余弦近邻） ----------------
        def _handle_graph(self):
            store = self.store_
            q = self._query()
            try:
                limit = int(q.get("limit") or 300)
            except Exception:
                limit = 300
            try:
                top_k = int(q.get("top_k") or q.get("topK") or 4)
            except Exception:
                top_k = 4
            mode = (q.get("mode") or "neighbors").strip().lower()
            all_pairs = mode in ("all", "full", "complete")
            try:
                payload = store.graph(limit=limit, top_k=top_k, all_pairs=all_pairs)
            except Exception as e:
                self._json({
                    "ok": False, "nodes": [], "edges": [],
                    "error": "%s: %s" % (type(e).__name__, e),
                })
                return
            # 没有向量时 store.graph 会给 ok=False —— 那是正常降级，不是错误
            self._json(payload)

        # -- /sleep/plan：算一遍睡觉要做什么（只算不做） ------------------
        def _handle_sleep_plan(self):
            store = self.store_
            try:
                self._json(store.sleep_plan())
            except Exception as e:
                self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)

        # -- /sleep/apply：按计划真的动卡片 -------------------------------
        def _handle_sleep_apply(self, payload):
            store = self.store_
            clusters = payload.get("clusters")
            if clusters is None:
                clusters = []
            try:
                result = store.apply_sleep(
                    clusters=clusters,
                    blur=bool(payload.get("blur", True)),
                    forget=bool(payload.get("forget", True)),
                )
            except Exception as e:
                self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)
                return
            self._json(result)

        # -- 写完卡：把推后的预热叫醒 + 后台补向量索引 --------------------
        def _notify_write(self):
            """写卡之后叫一下 on_write（不阻塞、不抛）。"""
            if on_write is None:
                return
            try:
                on_write()
            except Exception:  # noqa: BLE001 - 补索引失败不许影响写入
                pass

        # -- /search：绝不 500 ------------------------------------------
        def _handle_search(self, payload):
            store = self.store_
            query = payload.get("query", "")
            # 首次检索 → 触发推后的模型预热（否则永远不预热）
            if on_search is not None:
                try:
                    on_search()
                except Exception:  # noqa: BLE001
                    pass
            try:
                top_k = payload.get("top_k", payload.get("topK", 8))
                res = store.search(
                    query,
                    top_k=int(top_k or 8),
                    mood=payload.get("mood") or None,
                    kind=payload.get("kind") or None,
                    kinds=payload.get("kinds") or None,
                    key=payload.get("key") or None,
                )
            except Exception as e:
                self._json(
                    {
                        "ok": False,
                        "results": [],
                        "degraded": True,
                        "error": "检索异常：%s: %s" % (type(e).__name__, e),
                    }
                )
                return
            body = {
                "ok": not res.get("error"),
                "query": query,
                "results": res.get("results") or [],
                "path": res.get("path"),
                "degraded": bool(res.get("degraded")),
            }
            if res.get("error"):
                body["error"] = res["error"]
            if res.get("gate"):
                # 闸门做了什么（top / 保留 / 丢掉）；调用方排查「为什么这轮没记忆」要看它
                body["gate"] = res["gate"]
            if res.get("modelPending"):
                # 模型那一路没在预算内跑完：这一轮是词面结果，不是降级
                body["modelPending"] = True
            self._json(body)

    return MemoryHandler


class MemorySidecarServer:
    """把 MemoryStore 包成一个 HTTP 服务。

    用法::

        srv = MemorySidecarServer(store, port=8788)
        srv.serve_forever()            # 阻塞；Ctrl+C 优雅退出

    测试里用 start() / stop()（后台线程，不阻塞）。
    """

    def __init__(self, store, host=DEFAULT_HOST, port=DEFAULT_PORT, warmup=True):
        self.store = store if store is not None else MemoryStore()
        # 冷启动：chromadb / bm25s / jieba 三个重 import 在后台预热
        # （store 构造时已经起过一次，这里再调一次是幂等的）——
        # 目的只有一个：**第一次检索不付这笔钱**。
        try:
            prewarm_imports()
        except Exception:  # noqa: BLE001 - 预热失败不许影响起服务
            pass
        self.host = host or DEFAULT_HOST
        validate_local_bind(self.host)
        self.requested_port = int(port or 0)
        self.warmup = bool(warmup)
        self.port = None
        self._httpd = None
        self._thread = None
        self._warmup_thread = None
        #: 补向量索引的后台线程（写卡时起）
        self._sync_thread = None
        #: 预热是否还没起过（推后预热：等第一次检索**或第一次写卡**再热）
        self._warmup_pending = bool(warmup)
        self._stop_lock = threading.Lock()

    # -- 组装 ------------------------------------------------------------
    def _make_httpd(self):
        httpd = BoundedHTTPServer((self.host, self.requested_port),
                                   make_handler(self.store,
                                               on_search=self._on_search,
                                               on_write=self._on_write))
        httpd.daemon_threads = True  # 关服务时不陪长连接耗着
        httpd.sidecar_port = int(httpd.server_address[1])
        httpd.started_at = time.time()
        return httpd

    def bind(self):
        if self._httpd is None:
            self._httpd = self._make_httpd()
            self.port = int(self._httpd.sidecar_port)
        return self._httpd

    def url(self):
        return "http://%s:%s" % (self.host, self.port)

    # -- 启动 / 停止 -----------------------------------------------------
    def start(self):
        """后台线程起服务（测试用）。返回实际端口（port=0 时由系统分配）。"""
        httpd = self.bind()
        self._thread = threading.Thread(
            target=httpd.serve_forever, name="memory-sidecar-http", daemon=True
        )
        self._thread.start()
        return self.port

    def serve_forever(self):
        """前台阻塞运行（命令行 serve 用）。"""
        httpd = self.bind()
        self._install_signal_handlers()
        log.info("监听 %s | 数据目录 %s | 记忆卡 %d | 模型预热 %s",
                 self.url(), self.store.data_dir, len(self.store._active_cards()),
                 "首次检索时" if self.warmup else "关闭")
        try:
            httpd.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            log.info("收到 Ctrl+C，正在退出")
        finally:
            self.stop()

    def _install_signal_handlers(self):
        def handler(signum, _frame):
            log.info("收到信号 %s，正在退出", signum)
            # shutdown() 会等 serve_forever 返回，不能在 serve_forever 所在线程里直接调
            threading.Thread(target=self.stop, daemon=True).start()

        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                signal.signal(sig, handler)
            except Exception:
                pass

    def stop(self):
        """优雅关闭：停止 accept 循环 + 关 socket（可重复调用）。"""
        with self._stop_lock:
            httpd, self._httpd = self._httpd, None
            thread, self._thread = self._thread, None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5)

    # -- 预热 ------------------------------------------------------------
    def _on_search(self):
        """第一次检索到了 → 这才开始预热模型。

        为什么推后：向量预热要 import torch 并加载模型，首次有明显开销。
        这些都是**派生数据**（可以从卡片重建），
        而且只有语义检索用得上 —— 服务起来就热清白白浪费一轮 CPU，
        而主人启动桌宠那几秒正是最忙的时候。

        BM25 词面腿从启动就能用；有卡片时才预热向量，精排按候选数量单独加载。
        store.search 在预算内等不完时仍先返回词面结果。
        """
        if not self._warmup_pending:
            return
        # 空库无候选可检索，保留延迟标记，首次真正写卡时再加载向量模型。
        if not self.store.health().get("cards", 0):
            return
        self._warmup_pending = False
        self._start_warmup()

    def _on_write(self):
        """写完卡 → 把推后的模型预热叫醒 + 后台补向量索引。

        为什么**写卡**也要触发预热：预热被推后到「第一次真的需要语义检索」，
        但写卡同样需要 —— 卡片进了 cards.json（真值）却没进向量索引时，
        主人看到的就是「这条没进向量库」，而且没人检索的话索引会一直空着。

        写路径**不等**模型：这里只起后台线程，写本身还是 ~2ms。
        预热还没起过 → 起预热（预热线程末尾会 sync_index + ensure_vector_index，
        刚写的那张卡自然进索引）；预热已经跑过 → 直接后台补索引。
        """
        if self._warmup_pending:
            self._warmup_pending = False
            self._start_warmup()
            return
        self._start_sync()

    def _start_sync(self):
        """后台补向量索引（不等它）。"""
        if self._sync_thread is not None and self._sync_thread.is_alive():
            return
        try:
            self.store.sync_index_async()
        except Exception:  # noqa: BLE001 - 补索引失败不许影响写入
            pass

    def _start_warmup(self):
        if not self.warmup or self._warmup_thread is not None:
            return
        self._warmup_thread = threading.Thread(
            target=self._warmup_worker, name="memory-sidecar-warmup", daemon=True
        )
        self._warmup_thread.start()

    def _warmup_worker(self):
        t0 = time.time()
        try:
            report = self.store.warmup()
        except Exception as e:
            report = {"error": "%s: %s" % (type(e).__name__, e)}
        # 预热期间可能又写进来几张卡 → 再补一次索引（写卡路径也会调 _on_write，
        # 但预热还没结束时那次会跟这一轮抢模型锁，这里补一刀保证不漏）
        try:
            self.store.sync_index()
        except Exception:  # noqa: BLE001
            pass
        log.info("模型预热完成 | 耗时 %d ms | %s",
                 int((time.time()-t0)*1000), json.dumps(report, ensure_ascii=False))


def serve(store=None, host=DEFAULT_HOST, port=DEFAULT_PORT, data_dir=None, warmup=True, **store_kwargs):
    """一步起服务（前台阻塞）。返回退出码。"""
    if store is None:
        store = MemoryStore(data_dir=data_dir, **store_kwargs)
        store.load()
    srv = MemorySidecarServer(store, host=host, port=port, warmup=warmup)
    srv.serve_forever()
    return 0


if __name__ == "__main__":  # pragma: no cover - 便于 python memory_sidecar/server.py 直接跑
    sys.exit(serve())
