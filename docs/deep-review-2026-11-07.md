审查基于提交 `96538ca` 及当前工作区。已有未提交修改按当前内容检查，本轮未修改生产代码。审查范围包括 `app/`、`memory_sidecar/`、`scripts/rvc/` 和相关测试；未对随仓库附带的模型运行环境逐一做依赖漏洞审计。

结论：18 项问题，其中高 4 项、中 13 项、低 1 项。以下代码是建议改法，尚未应用到生产代码；跨模块调整处注明了接入要求。

验证：115 项相关测试通过；`ruff check app memory_sidecar scripts/rvc` 通过。隔离探针另行验证了现有测试未覆盖的异常与并发情况，使用临时数据库、合成凭据和本机测试 HTTP 服务，没有访问真实邮箱、调用模型或修改网络配置。主探针在 `tests/_artifacts/deep_review_20261107/probe.py`，结果在同目录 `probe.json`。

**1. 音频解析入口允许请求内网地址**

- [严重程度：高]
- 问题所在行号：`scripts/rvc/audio_source.py:36–49、167–169、201–202`。
- 问题描述：`http_url()` 只检查协议、主机名和 URL 用户信息，没有检查 IP 地址或 DNS 解析结果；重定向和页面里的媒体链接也没有公网校验。由模型或网页提供的地址可以进入本机、内网或云元数据地址。探针请求本机 `/private` 成功，服务端实际收到一次请求。音频文件头验证发生在发出请求之后，无法阻止 SSRF。
- 修复建议：把 `_webfetch.py` 已有的 `_resolve_public_address()` 提取为公共模块，音频与正文抓取共用。每次重定向和媒体候选都重新校验、固定连接到已验证 IP；禁用自动重定向，保持 Host 和 TLS SNI。下面使用现有函数展示可直接复用的连接方式，接入后须用此流替换 `urllib` 自动重定向流：

```python
from contextlib import contextmanager
import httpx
from app.agents.tools._webfetch import _resolve_public_address

@contextmanager
def open_public_stream(raw_url, headers, timeout):
    url = httpx.URL(raw_url)
    if url.scheme not in {"http", "https"} or url.userinfo:
        raise ValueError("音源地址无效")
    address = _resolve_public_address(url)
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        with client.stream(
            "GET", url.copy_with(host=address),
            headers={**headers, "Host": url.netloc.decode("ascii")},
            extensions={"sni_hostname": url.host}, timeout=timeout,
        ) as response:
            yield response
```

**2. 空白名单前缀会恢复默认放行规则**

- [严重程度：高]
- 问题所在行号：`app/agents/tools/_core.py:685–690`。
- 问题描述：`prefixes = policy.prefixes or prefixes` 把显式的 `prefixes: []` 当成未配置，恢复默认 `mcp_aw_`、`mcp_fs_`。封存后的生产注册表仍会允许未列入精确白名单、但属于这两个前缀的工具。隔离验证中 `mcp_fs_unlisted` 被白名单判断放行。等级检查可能继续限制执行，但不能代替管理员设置的白名单。
- 修复建议：配置存在时尊重空集合，只在整段配置不存在时使用默认值。

```python
policy = load_tool_allowlist()
exact = frozenset()
prefixes = DEFAULT_ALLOWLIST_PREFIXES
if policy is not None and policy.from_yaml:
    exact = policy.exact
    prefixes = policy.prefixes
# 后续保留原有 sealed / baseline 判断。
```

**3. Host / Origin 校验不能充当身份认证**

- [严重程度：中]
- 问题所在行号：`app/core/network/local_http.py:18–37`；`app/core/pet_control.py:94`；`app/modules/console/dashboard.py:1243–1249、1842`。
- 问题描述：默认仅监听 loopback，且能够阻止通常的浏览器跨站请求；这一点已有测试覆盖。但原生 HTTP 客户端可以自行设置 Host 并不发送 Origin，直接读取或修改数据。测试请求未携带凭据，控制服务返回 200 并执行了写入。若用户通过 `--host 0.0.0.0` 等方式开放监听，这会扩大为远程未认证访问。若产品明确只信任同一 Windows 用户的所有本地进程，默认 loopback 场景属于信任边界限制，不能说成任意网页都能利用。
- 修复建议：默认禁止非 loopback 绑定；需要开放监听时必须启用令牌或其他认证。控制服务、sidecar、Dashboard 使用一致的鉴权规则，浏览器通过启动器引导取得 HttpOnly 会话 Cookie，令牌不得写入查询参数或日志。服务端校验示例：

```python
import ipaddress
import secrets

def validate_bind(host, token):
    if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
        if not token:
            raise ValueError("开放监听必须配置认证令牌")

def authenticated(headers, expected):
    if not expected:
        return False
    supplied = headers.get("Authorization", "")
    return secrets.compare_digest(supplied, "Bearer " + expected)
```

**4. 响应脱敏遗漏环境变量中的真实密钥**

- [严重程度：中]
- 问题所在行号：`app/modules/console/dashboard.py:144–170、1251`。
- 问题描述：只从 `config.yaml` 中收集名称包含 `api_key` 的值，遗漏项目支持的 `TAVILY_API_KEY` 等环境来源，也没有统一处理 password、secret、token。若工具结果或异常携带这些值，现有兜底会原样输出。测试把合成环境密钥放入测试接口响应，HTTP 200 中可见原值。这说明脱敏兜底缺失，不代表扫描发现了仓库硬编码真实密钥。
- 修复建议：优先在日志和接口字段构造时过滤，兜底使用统一的有效凭据集合；以下是对当前收集函数的最小补充，文件遍历应采用相同的字段判断：

```python
import os
import re

SECRET_NAME = re.compile(r"(^|_)(api_key|password|secret|token)$", re.I)

def collect_secrets(node, out):
    if isinstance(node, dict):
        for key, value in node.items():
            if SECRET_NAME.search(str(key)) and isinstance(value, str):
                if value.strip():
                    out.add(value.strip())
            else:
                collect_secrets(value, out)
    elif isinstance(node, list):
        for value in node:
            collect_secrets(value, out)

collect_secrets(dict(os.environ), out)
```

**5. 运行中的 SQLite 备份缺失 WAL 数据，且部分失败也报告成功**

- [严重程度：高]
- 问题所在行号：`app/modules/console/dashboard.py:1065–1088、1121–1124`。
- 问题描述：直接把 `.db` 文件压进 ZIP，没有使用 SQLite 在线备份 API。开启 WAL 的库可能有已提交数据仅存在 `-wal` 中。隔离测试中源库有一条记录，接口报告 `ok=True`，恢复后连表都不存在。另外，单个文件的 `OSError` 被加入 skipped，但最终仍然返回成功，不符合“备份成功才执行维护”的语义。
- 修复建议：对数据库先生成一致性快照，再压缩；必需文件缺失或复制失败时使备份失败，维护入口据此停止。不要把正在变化的主库和 WAL 分别复制当成一致性快照。

```python
import sqlite3

def snapshot_database(source, destination):
    uri = source.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as src:
        with sqlite3.connect(destination) as dst:
            src.backup(dst)

# 在临时目录生成 snapshot，再执行 zf.write(snapshot, arcname=src.name)。
# 备份结果必须反映 required_files 中的任何失败。
ok = not skipped and set(required_files) <= set(packed_names)
```

**6. 设置保存失败被吞掉，内存与磁盘不一致**

- [严重程度：高]
- 问题所在行号：`app/core/configuration/settings_store.py:75–80、87–104`；`app/core/configuration/pet_settings.py:330–335`。
- 问题描述：先改 `_data`，再保存；`_save()` 只记录失败，不抛出或返回错误，上层会继续应用设置并报告保存成功。模拟 `os.replace` 失败后，内存为 new，文件为 old。重启后设置回退，模型配置和语音开关等可能显示与实际行为不一致。模型配置还先写 config.yaml，再写 settings.json，跨文件一致性也须处理。
- 修复建议：持久化失败必须向上传播，并回滚内存；模型配置优先明确唯一真值，避免两个文件各自保存同一组值。最小修复如下：

```python
# _save() 清理临时文件并记录日志后，补上 raise。
def set_many(self, values):
    with self._lock:
        previous = self._data.copy()
        self._data = {**previous, **values}
        try:
            self._save()
        except Exception:
            self._data = previous
            raise

def set(self, key, value):
    self.set_many({key: value})
```

**7. 原子替换不能防止并发编辑丢失更新**

- [严重程度：中]
- 问题所在行号：`app/agents/tools/_file.py:534–551、607–635`。
- 问题描述：`edit_file` 和 `multi_edit` 的读取、校验、备份、写入之间没有同一把文件锁。两个工具同时读取旧内容，各自修改不同片段，后写入的一方覆盖另一方。隔离复现预期 `ALPHA BETA`，实际为 `ALPHA beta`，两个调用都认为自己完成了修改。
- 修复建议：两个入口共用同一份按规范化路径命名的跨进程锁，并锁住完整读改写区间；仅锁 `_atomic_write_text()` 不够。若采用 `filelock`，将它显式加入项目依赖。

```python
from filelock import FileLock

def edit_with_lock(path, transform):
    path = path.resolve()
    with FileLock(str(path) + ".pet-edit.lock", timeout=10):
        before = path.read_text(encoding="utf-8")
        after = transform(before)  # 在锁内完成匹配数校验和替换
        backup = backup_file(path)
        _atomic_write_text(path, after)
        return backup
```

**8. 邮件已缓存但通知失败，后续不会补发通知**

- [严重程度：中]
- 问题所在行号：`app/modules/mail/service.py:252–263`。
- 问题描述：先提交 messages，再向独立通知库 publish。publish 失败后，同步虽然报错，下一次 INSERT OR IGNORE 的 rowcount 已是 0，永久跳过通知，然后推进 cursor。隔离复现最终有两封邮件、cursor=2，但新邮件通知数为 0。
- 修复建议：在 mail.db 增加通知待发送表，与邮件缓存同一事务提交；后台重试，使用已有固定通知 key 保持幂等。

```python
# 初始化时创建 mail_notification_pending(message_id TEXT PRIMARY KEY)。
with self.connection() as conn:
    inserted = conn.execute(insert_sql, message_values).rowcount
    if inserted and not fresh and not seen:
        conn.execute("INSERT OR IGNORE INTO mail_notification_pending VALUES(?)",
                     (message_id,))

# 此处的 metadata 从待发送行关联到 messages 读取，不依赖当前同步批次。
for message_id, metadata in pending_notifications:
    self.notifications.publish(
        metadata["subject"], metadata["sender"], category="email",
        target="inbox", source="邮箱", key="mail:" + message_id,
        metadata={"mail_id": message_id},
    )
    with self.connection() as conn:
        conn.execute("DELETE FROM mail_notification_pending WHERE message_id=?",
                     (message_id,))
```

**9. 合法 JSON 的非对象根节点会使设置读取崩溃**

- [严重程度：中]
- 问题所在行号：`app/core/configuration/settings_store.py:36、85`。
- 问题描述：JSON 解析成功就赋给 `_data`，没有检查对象类型。`[]`、`null`、`42` 都能通过加载，但第一次 `get()` 发生 AttributeError。此问题是数据结构校验缺失，不是 JSON 反序列化执行代码。
- 修复建议：校验根节点，损坏时保留原文件、读取经过校验的备份或使用空对象，同时显示恢复提示。

```python
data = json.loads(self.path.read_text(encoding="utf-8"))
if not isinstance(data, dict):
    raise ValueError("设置文件根节点必须是对象")
self._data = data
# 由现有异常分支保留 self._data = {}，不得覆盖异常原文件。
```

**10. 工具参数转换异常逃出统一错误处理**

- [严重程度：中]
- 问题所在行号：`app/agents/tools/_core.py:841–849`。
- 问题描述：`dict(arguments or {})` 可能抛 TypeError/ValueError，而这里仅捕获 JSONDecodeError。模型或 MCP 给出整数、普通列表时，无法得到约定的 bad_args 结果。隔离验证 `42` 抛 TypeError、`['x']` 抛 ValueError。
- 修复建议：先区分字符串、对象、空值；不对任意值调用 dict，并在进入工具前应用统一参数 Schema 验证。

```python
try:
    args = json.loads(arguments) if isinstance(arguments, str) else arguments
except (json.JSONDecodeError, TypeError, ValueError):
    return ToolResult("error", "错误：参数不是合法 JSON", error_code="bad_args")
if args is None:
    args = {}
if not isinstance(args, dict):
    return ToolResult("error", "错误：参数必须是对象", error_code="bad_args")
```

**11. 脚本超时后，派生进程仍继续执行**

- [严重程度：中]
- 问题所在行号：`app/agents/tools/_runner.py:98–111`。
- 问题描述：`subprocess.run(timeout=...)` 只终止直接子进程，没有管理派生进程。隔离测试中父脚本超时后，子进程仍在约 1.5 秒时写出了标记文件。涉及用户已确认执行的脚本，不是未授权远程执行，但“已超时”并不代表动作已停止，可能继续占资源或操作文件。
- 修复建议：Windows 使用 Job Object 绑定子进程树并设置关闭即杀死，POSIX 使用新进程组；至少复用项目现有的树终止机制。以下是 Windows 的最低限度修复，Job Object 能进一步覆盖父进程提前退出等情况：

```python
proc = subprocess.Popen(
    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    text=True, encoding="utf-8", errors="replace", cwd=str(p.parent),
    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
)
try:
    out, err = proc.communicate(timeout=timeout)
except subprocess.TimeoutExpired:
    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                   capture_output=True, timeout=10)
    proc.communicate(timeout=5)
    return "错误：执行超时，已终止脚本进程树"
```

**12. 正文抓取先完整下载，再按字符数截断**

- [严重程度：中]
- 问题所在行号：`app/agents/tools/_webfetch.py:71–86`。
- 问题描述：`c.get()` 会完整缓冲响应，`max_chars` 仅限制提取后的输出。大页面、压缩膨胀或持续返回内容会占用大量内存和执行时间。隔离测试中 2 MB 正文完整进入处理流程，即使调用要求只返回 200 字。网络读取超时也不等于一次抓取的总时限。
- 修复建议：采用 streaming，在解压后的字节流上限制大小，并检查整体 deadline；重定向也计入同一预算。

```python
deadline = time.monotonic() + 15
chunks, received = [], 0
with c.stream("GET", pinned_url, headers=request_headers,
              extensions={"sni_hostname": current_url.host}) as response:
    response.raise_for_status()
    for chunk in response.iter_bytes(16384):
        received += len(chunk)
        if received > 2 * 1024 * 1024 or time.monotonic() >= deadline:
            raise ValueError("页面过大或抓取超时")
        chunks.append(chunk)
    html = b"".join(chunks).decode(response.encoding or "utf-8", "replace")
```

**13. HTTP 客户端缓存按域名和浮点超时无限增长**

- [严重程度：中]
- 问题所在行号：`app/agents/tools/_http.py:37–45`；`app/agents/tools/_webfetch.py:66–69`。
- 问题描述：Host 进入客户端创建参数，导致访问每个新域名产生独立 client；音源搜索把不断变化的剩余秒数作为 timeout 传入，也会制造更多 key。缓存没有数量上限，只在 close_all 时释放。隔离测试访问 100 个不同 Host 后保留 100 个 client。每个实例都有连接池，长期运行会积累连接和内存。
- 修复建议：按少数固定的传输策略缓存；Host、UA 和精确超时放到请求参数，勿写入缓存 key。不要直接用无引用计数的 LRU 并在淘汰时 close，否则可能关闭仍在使用的共享 client。

```python
c = _http.get_client(15.0, follow_redirects=False, trust_env=False)
with c.stream(
    "GET", current_url.copy_with(host=address),
    headers={"Host": current_url.netloc.decode("ascii"),
             "User-Agent": "Mozilla/5.0 (Smart-Desktop-Pet)"},
    extensions={"sni_hostname": current_url.host},
    timeout=remaining_seconds,
) as response:
    ...
# Tavily 同样使用固定配置的 client，client.post(..., timeout=remaining_seconds)。
```

**14. async 路由和中间件执行阻塞 IO**

- [严重程度：中]
- 问题所在行号：`app/modules/console/dashboard.py:1251、1270–1280`。
- 问题描述：`async def` 路由直接执行同步 SQLite 读取、JSON 反序列化；异步中间件每次请求同步读 YAML。运行记录多或磁盘忙时阻塞整个 Web 事件循环。注入 350ms 同步查询后，原本 30ms 的异步定时器约 381ms 才运行，确认其他请求会受影响。
- 修复建议：同步路由改为普通 def，让 FastAPI 使用线程池；必须保留 async 的中间件通过线程池读文件，进一步按文件版本缓存配置。

```python
from starlette.concurrency import run_in_threadpool

@app.get("/api/stats")
def stats():
    return _recorder.stats()

@app.get("/api/runs/{rid}")
def run_detail(rid: str):
    result = _recorder.get_run(rid)
    if result is None:
        raise HTTPException(404, "运行记录不存在")
    return result

# 位于异步中间件：
_secrets.update(await run_in_threadpool(_secret_values, _root))
```

**15. 运行列表无合法范围限制，并重复加载全部事件**

- [严重程度：中]
- 问题所在行号：`app/modules/console/dashboard.py:1275–1276`；`app/agents/runtime/trace.py:366–393`；`app/modules/console/static/dashboard.html:3598–3599、3929`。
- 问题描述：`limit=-1` 在 SQLite 表示不限制，探针读取了全部测试记录。即使默认值正常，列表也会连带读取最近每条 run 的全部事件；前端每 5 秒重新请求 100 条，详细事件在详情接口又加载一次。现有代码已经消除了 SQL N+1，但查询和序列化体量仍然过大，负数还可能触发 SQL 参数数上限。
- 修复建议：端点和 recorder 双层限界；列表默认只返回摘要，详情独立分页读取事件。变更返回契约时同步更新调用方和测试。

```python
from fastapi import Query

@app.get("/api/runs")
def runs(limit: int = Query(50, ge=1, le=100)):
    return _recorder.list_runs(limit=limit, include_events=False)

def list_runs(self, limit=50, *, include_events=False):
    limit = max(1, min(int(limit), 100))
    with self._conn() as conn:
        rows = conn.execute(
            "SELECT * FROM runs ORDER BY started_at DESC,rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
        runs = [_row_to_run(row) for row in rows]
        if not include_events:
            return runs
        # 兼容需要事件的内部调用，保留已有批量查询逻辑。
```

**16. 邮件搜索退化为全量扫描和 JSON 解码**

- [严重程度：中]
- 问题所在行号：`app/modules/mail/service.py:291–315`。
- 问题描述：一旦 search 非空就不加 LIMIT，先取全部邮件、反序列化 metadata，再在 Python 中过滤和分页。发件箱还 SELECT *，把不参与搜索的完整正文一起读出。隔离测试确认搜索查询没有 LIMIT。这会使每次输入搜索词的成本随邮箱历史持续增长。
- 修复建议：提取 subject、sender 作为数据库列，同步时维护，迁移时分批回填；在 SQL 中参数绑定筛选并分页。对大邮箱进一步采用 FTS5；原有大小写匹配需求应单独定义，SQLite lower 默认不完整支持 Unicode casefold。

```python
predicate = "account=? AND (instr(subject_search,?)>0 OR instr(sender_search,?)>0)"
needle = search.casefold()
args = (config["id"], needle, needle)
total = conn.execute("SELECT COUNT(*) FROM messages WHERE " + predicate,
                     args).fetchone()[0]
rows = conn.execute(
    "SELECT id,metadata,read_at FROM messages WHERE " + predicate +
    " ORDER BY received DESC,uid DESC LIMIT ? OFFSET ?",
    (*args, 30, offset),
).fetchall()
# subject_search、sender_search 存入时即进行 Python casefold()。
```

**17. 本地 HTTP 请求体读取缺少截止时间和并发上限**

- [严重程度：中]
- 问题所在行号：`app/core/pet_control.py:94、144–150`；`memory_sidecar/server.py:96–102、371`。
- 问题描述：虽然 Content-Length 有大小上限，但 `rfile.read(length)` 没有设置连接超时或请求截止时间。客户端声明长度后只发送一点，就能长期占用一个 ThreadingHTTPServer 线程；无连接并发上限会进一步放大。探针发送不完整请求后，处理线程保持等待，关闭测试连接后才释放。默认 loopback 限制了攻击来源，不应描述成默认公网可利用。
- 修复建议：设置握手/请求头的空闲超时，对正文设置绝对截止时间，拒绝负长度和不支持的 Transfer-Encoding；服务器层限制同时活跃连接。

```python
def setup(self):
    super().setup()
    self.connection.settimeout(5)

def read_body(self, length):
    if not 0 <= length <= MAX_BODY_BYTES:
        raise ValueError("请求体长度无效")
    deadline, body = time.monotonic() + 10, bytearray()
    while len(body) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("读取请求超时")
        self.connection.settimeout(min(2, remaining))
        part = self.rfile.read1(min(65536, length - len(body)))
        if not part:
            raise ValueError("请求体不完整")
        body.extend(part)
    return bytes(body)
```

**18. 核心模块过大，历史过程注释多于当前约束说明**

- [严重程度：低]
- 问题所在行号：`app/modules/console/dashboard.py:1168–1837`；`app/ui/chat_window/__init__.py:6540–6783`；`app/core/configuration/settings_store.py:93–98`。
- 问题描述：AST 统计 `create_app()` 长达 670 行，聊天 Markdown 渲染函数 244 行，聊天窗口模块还有大量 UI、业务和持久化职责。部分注释重复描述旧实现、事故经过、版本阶段，增加维护噪音；例如 set_many 注释中的逐字符 API key 场景已难以帮助理解当前不变量。长函数本身不等于功能缺陷，但会提高安全规则遗漏、异常分支漏测和重复实现的概率。
- 修复建议：按路由域、纯渲染和服务层拆分；注释保留输入、输出、锁和一致性约束，历史原因移入变更记录。保持既有 API 与外观，拆分时做契约回归。

```python
# app/modules/console/run_routes.py
from fastapi import APIRouter, Query

def run_router(recorder):
    router = APIRouter(prefix="/api")

    @router.get("/runs")
    def runs(limit: int = Query(50, ge=1, le=100)):
        return recorder.list_runs(limit, include_events=False)

    return router

# create_app() 负责装配，数据库操作留在 recorder。
app.include_router(run_router(_recorder))

# SettingsStore.set_many() 的说明可简化为：
"""持锁批量更新；落盘成功后生效，失败恢复旧值并上报。"""
```

本次没有确认的漏洞类别与验证边界：

- SQL 注入：检查到的业务查询主要使用占位符；动态表名、排序或列名来自固定分支或白名单，未将这些位置的 f-string 单独误报为注入。
- NoSQL 注入：记忆向量查询未发现把不受控请求直接作为操作符或过滤表达式执行的证据。
- XSS：邮箱正文提取为纯文本，前端主要经 esc() 输出；原生聊天使用 QTextBrowser 且渲染前转义。发现个别未转义的内部 ID，但其来源是程序生成 UUID，未确认可利用的外部输入链，故未作为漏洞上报。这不等于完整动态 XSS 验收。
- 硬编码真实密钥：对 Git 跟踪文本做模式扫描，没有发现可确认的真实密钥。第 4 项是运行时脱敏来源遗漏。未输出本机真实凭据。
- 反序列化执行：检查的一方代码未发现 pickle.loads、任意 yaml.load 或 eval 执行不受信输入的路径；JSON 非对象崩溃作为第 9 项报告。第三方模型加载、PyTorch 权重格式及安装依赖不在本次完整供应链审计范围内。
- 未执行真实邮箱收发、模型推理或完整原生桌面交互；这些不在本次代码审查验证结果中。

修复顺序建议：1、2、5、6 优先；随后处理 3、4、7、8、11；再处理边界输入、请求预算、缓存和分页；最后单独拆分大模块。
