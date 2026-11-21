"""聊天 Markdown 纯渲染；图片注册由调用者提供的映射承接。"""
import re
from .utils import _html_escape, _img_open_key


def render_markdown(text: str, *, viewport_width=0, image_map=None) -> str:
    """把 Markdown 文本渲染为 HTML（MiniMax Code 风格的 CommonMark 子集）。

    支持:
      - ```fenced code``` 代码块 (映射到 <pre><code>)
      - `inline code` 行内代码
      - **bold** / *italic* / ~~strike~~ (忽略 strike,treat as italic 防止 XSS-like pattern)
      - ## / ### / #### 标题 (H2/H3/H4，MiniMax Code 不真的用 H1 给正文)
      - - / * 无序列表 (整段包成 <ul><li>)
      - 1. / 2. 有序列表 (整段包成 <ol><li>)
      - > blockquote 引用块
      - --- hr 水平分隔线
      - [text](url) 链接
      - | col | col | 表格 (简化 GFM 表格)

    实现约束：块元素 (代码块 / 标题 / 列表 / 引用 / 表格) 必须在 HTML 转义
    之前抽出来匹配 (因为 `>` 转义后会变成 `&gt;` 而 blockquote 的 `^>` 模式
    看不见了), 用 placeholder 保留位置, 最后再还原成 HTML。
    """
    image_map = image_map if image_map is not None else {}

    if not text:
        return ""

    # 在 HTML 转义前先把所有块元素抽出来, 留给最后还原
    blocks: list[str] = []
    def _stash(html: str) -> str:
        blocks.append(html)
        return f"\x00B{len(blocks) - 1}\x00"

    def _inline_md(src: str) -> str:
        """行内 markdown → HTML（行内代码 / 图片 / 链接 / 加粗 / 斜体）。

        提成函数是因为**块级元素里的行内标记也要渲染**：
        列表项里的加粗、引用里的行内代码，原来显示成原样标记
        （块元素是在行内处理之前被抽走的，行内规则够不着它们）。
        """
        # 行内元素 —— 先做 code (避免被误判)
        src = re.sub(r"\x60([^\x60\n]+)\x60", r"<code>\1</code>", src)

        # v8 markdown 图片 ![alt](url) → <img src=url>
        # 缩略图固定上限 (340px) + 点击放大看原图。KEY 用 sha1[:10] 稳定，
        # 同一 URL 同一 key，重渲染不丢映射，避免 QUrl 对 data: 长 base64 截断
        def _img(m: "re.Match[str]") -> str:
            alt = m.group(1)
            url = m.group(2)
            if not re.match(r"^(https?|file|data):", url, re.IGNORECASE):
                return m.group(0)
            # 上限 340 防大屏时图过大，下限 200 防小屏时图过窄
            try:
                vp_w = viewport_width
            except Exception:
                vp_w = 0
            if vp_w and vp_w > 200:
                thumb_w = max(200, min(340, int(vp_w * 0.85)))
            else:
                thumb_w = 340  # 没 layout / 测试环境 fallback
            key = _img_open_key(url)
            image_map.setdefault(key, url)
            return (
                f'<a href="#img-{key}" title="点击放大" '
                f'style="text-decoration:none;display:inline-block;">'
                f'<img src="{url}" alt="{alt}" width="{thumb_w}" '
                f'style="display:block;width:{thumb_w}px;height:auto;'
                f'max-width:100%;border-radius:8px;margin:2px 0;'
                f'cursor:zoom-in;"/>'
                f'</a>'
            )
        src = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", _img, src)

        # 链接 [text](url)  (允许 http/https/mailto/img-open; 后者由
        #    _on_chat_anchor_clicked 路由到 _show_image_popup 弹原图 QDialog)
        def _link(m: "re.Match[str]") -> str:
            label = m.group(1)
            url = m.group(2)
            if re.match(r"^(https?|mailto|img-open):", url, re.IGNORECASE):
                return f'<a href="{url}">{label}</a>'
            return m.group(0)
        src = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _link, src)

        # 加粗 (必须先于斜体,避免被斜体提前消耗)
        src = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", src)
        src = re.sub(r"__([^_\n]+)__", r"<strong>\1</strong>", src)

        # 斜体
        src = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", src)
        src = re.sub(r"(?<!_)_([^_\n]+)_(?!_)", r"<em>\1</em>", src)
        return src

    # 1a. ```fenced code``` —— 同时保留原 char 内容, 不转义
    def _save_code(m: "re.Match[str]") -> str:
        lang = m.group(1) or ""
        body = m.group(2)
        # 代码正文必须**转义**：它是代码，不是 HTML。
        # 原来原文直接塞进去 → "if a < b and c > d:" 里的 "< b and c >"
        # 被当成标签吞掉，代码显示成 "if a  d:"（内容凭空少一截）。
        return _stash(
            f'<pre><code data-lang="{_html_escape(lang)}">'
            f'{_html_escape(body)}</code></pre>'
        )
    text = re.sub(r'```(\w+)?\n(.*?)```', _save_code, text, flags=re.DOTALL)

    # 1b. 水平分隔线 (3+ 个 -)
    text = re.sub(r'(?m)^-{3,}\s*$',
                  lambda _: _stash('<hr/>'), text)

    # 1c. 标题 (## ... / ### ... / #### ...)
    text = re.sub(r'(?m)^####\s+(.+?)\s*$',
                  lambda m: _stash(
                      f'<h4>{_inline_md(_html_escape(m.group(1)))}</h4>'), text)
    text = re.sub(r'(?m)^###\s+(.+?)\s*$',
                  lambda m: _stash(
                      f'<h3>{_inline_md(_html_escape(m.group(1)))}</h3>'), text)
    text = re.sub(r'(?m)^##\s+(.+?)\s*$',
                  lambda m: _stash(
                      f'<h2>{_inline_md(_html_escape(m.group(1)))}</h2>'), text)
    text = re.sub(r'(?m)^#\s+(.+?)\s*$',
                  lambda m: _stash(
                      f'<h1>{_inline_md(_html_escape(m.group(1)))}</h1>'), text)

    # 1d. 引用块 (> ...)
    def _save_blockquote(m: "re.Match[str]") -> str:
        inner = m.group(0)
        inner = re.sub(r'(?m)^>\s?', '', inner)
        # 引用块正文同样要转义（块元素是在转义**之前**抽出来的），
        # 块里的行内标记也要渲染
        inner_html = _inline_md(_html_escape(inner)).replace("\n", "<br/>")
        return _stash(f'<blockquote>{inner_html}</blockquote>')
    text = re.sub(r'(?:^>.*\n?)+', _save_blockquote, text, flags=re.MULTILINE)

    # 1e. 无序列表 (整段连续 - / * 行包一个 <ul>)
    def _save_ul(m: "re.Match[str]") -> str:
        items = re.findall(r'^[-*]\s+(.+?)\s*$', m.group(0), flags=re.MULTILINE)
        return _stash('<ul>' + ''.join(
            f'<li>{_inline_md(_html_escape(it))}</li>' for it in items) + '</ul>')
    text = re.sub(r'(?:^[-*]\s+.+\n?)+', _save_ul, text, flags=re.MULTILINE)

    # 1f. 有序列表 (整段连续 "1. ..." 行包一个 <ol>)
    def _save_ol(m: "re.Match[str]") -> str:
        items = re.findall(r'^\d+\.\s+(.+?)\s*$', m.group(0), flags=re.MULTILINE)
        return _stash('<ol>' + ''.join(
            f'<li>{_inline_md(_html_escape(it))}</li>' for it in items) + '</ol>')
    text = re.sub(r'(?:^\d+\.\s+.+\n?)+', _save_ol, text, flags=re.MULTILINE)

    # 1g. 表格 (简化 GFM)
    #
    # 三件必须做对，否则表格会「变形」（实测）：
    # 首尾竖线**可有可无**（GFM 允许 `a | b` 这种写法）——
    #    原来要求每行都以 | 开头，无竖线的表整张退回成带 | 的纯文本；
    # 单元格里的 `\|` 是**内容**不是分隔符 —— 原来会把它切开，列就错位了；
    # 行列数不齐（模型少写一列 / 多写一列）—— 原来直接照抄，
    #    Qt 会按最大列数排版，短行留空 → 表格参差不齐。
    def _split_row(line: str) -> list:
        """一行表格 → 单元格列表（首尾竖线可省；转义竖线还原成 |）。"""
        s = line.strip()
        if s.startswith('|'):
            s = s[1:]
        if s.endswith('|') and not s.endswith('\\|'):
            s = s[:-1]
        cells = re.split(r'(?<!\\)\|', s)
        return [c.strip().replace('\\|', '|') for c in cells]

    def _is_delimiter(line: str) -> bool:
        """是不是 GFM 的分隔行（|---|---| / :---:|）。"""
        cells = _split_row(line)
        if len(cells) < 2:
            return False
        return all(re.fullmatch(r':?-{1,}:?', c.replace(' ', ''))
                   for c in cells)

    def _save_table(m: "re.Match[str]") -> str:
        lines = [ln for ln in m.group(0).splitlines() if ln.strip()]
        if len(lines) < 2 or not _is_delimiter(lines[1]):
            return m.group(0)
        header_cells = _split_row(lines[0])
        ncol = max(1, len(header_cells))
        body_rows = []
        for ln in lines[2:]:
            cells = _split_row(ln)[:ncol]          # 多余的列丢掉
            cells += [''] * (ncol - len(cells))   # 缺的列补空 → 行列对齐
            body_rows.append(
                '<tr>' + ''.join(
                    f'<td>{_inline_md(_html_escape(c))}</td>'
                    for c in cells) + '</tr>'
            )
        head = (
            '<tr>' + ''.join(
                f'<th>{_inline_md(_html_escape(c))}</th>'
                for c in header_cells) + '</tr>'
        )
        return _stash('<table>' + head + ''.join(body_rows) + '</table>')

    # 表头行 + **第二行必须是分隔行**才当表格 —— 靠这条把普通正文挡在外面，
    # 又能让「正文里有竖线」的段落不被误吞（分隔行不成立时整段原样返回）。
    text = re.sub(
        r'^[ \t]*(?P<head>[^\n]*\|[^\n]*)\n'
        r'[ \t]*(?P<sep>[ \t]*\|?[ \t]*:?-+:?[ \t]*'
        r'(?:\|[ \t]*:?-+:?[ \t]*)*\|?)[ \t]*\n'
        r'(?P<body>(?:[ \t]*[^\n]*\|[^\n]*\n?)*)',
        _save_table, text, flags=re.MULTILINE,
    )

    # 现在可以安全 HTML 转义 (因为块元素都已抽走, 不会误伤)
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")

    # 行内元素（行内代码 / 图片 / 链接 / 加粗 / 斜体）
    text = _inline_md(text)

    # 段落: 双换行分段 + **块元素必须自己成块**
    #
    # 占位符**最后才还原**（第 8 步）：代码块正文里有换行，
    # 先还原再分段的话，段落切分会切进 <pre> 里 →
    # 生成 "<p>…<pre><code>a = 1<p>return a</code></pre></p>" 这种坏 HTML
    #（代码块变形 + 后面的正文被吞进代码块里）。实测：带空行的代码块必坏。
    paragraphs = re.split(r'\n{2,}', text)
    out_paragraphs: list[str] = []
    for para in paragraphs:
        if not para.strip():
            continue
        # 段落里的块占位符要摘出来单独成块 —— 块元素不能待在 <p> 里
        for part in re.split(r'(\x00B\d+\x00)', para):
            if not part.strip():
                continue
            if re.fullmatch(r'\x00B\d+\x00', part):
                out_paragraphs.append(part)
                continue
            chunk = part.strip()
            if (chunk.startswith('<h') or chunk.startswith('<ul')
                    or chunk.startswith('<ol') or chunk.startswith('<pre')
                    or chunk.startswith('<blockquote')
                    or chunk.startswith('<hr') or chunk.startswith('<table')):
                out_paragraphs.append(chunk)
            else:
                out_paragraphs.append(
                    '<p>' + chunk.replace("\n", "<br/>") + '</p>'
                )

    # 还原所有占位 (代码块 + 其他块元素) —— 必须排在分段之后
    html_out = "".join(out_paragraphs)
    for i, blk in enumerate(blocks):
        html_out = html_out.replace(f"\x00B{i}\x00", blk)
    return html_out

