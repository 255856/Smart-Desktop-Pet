"""真实 MIME 内嵌图与按需远程图片的清洗回归。"""
from email.message import EmailMessage

from app.modules.mail.content import parse_message, safe_mail_html


def test_mime_cid_and_content_location_are_rendered_without_network():
    message = EmailMessage()
    message.set_content("图片测试")
    message.add_alternative('<p><img src="cid:%50IC%40mail"><img src="images/logo.png"></p>', subtype="html")
    html = message.get_payload()[1]
    html.add_related(b"inline-image", maintype="image", subtype="png", cid="<PIC@mail>")
    html.add_related(b"location-image", maintype="image", subtype="jpeg")
    html.get_payload()[2]["Content-Location"] = "images/logo.png"
    result = parse_message(message.as_bytes())
    assert 'src="data:image/png;base64,' in result["body_html"]
    assert 'src="data:image/jpeg;base64,' in result["body_html"]
    assert "data-remote-src" not in result["body_html"]


def test_external_images_are_inert_and_active_content_is_removed():
    result = safe_mail_html('''<img src="https://images.example.com/a.png?x=1&amp;y=2" onerror="bad()">
        <img src="http://127.0.0.1/private"><img src="javascript:bad()"><img src="file:///secret">
        <script>bad()</script><iframe src="https://evil.example"></iframe>
        <img src="data:image/png;base64,aW1hZ2U="><img src="data:image/svg+xml;base64,PHN2Zz4=">''')
    assert 'data-remote-src="https://images.example.com/a.png?x=1&amp;y=2"' in result
    assert ' src="https://' not in result
    assert 'src="data:image/png;base64,aW1hZ2U="' in result
    assert all(s not in result for s in ("127.0.0.1", "javascript:", "file:", "svg+xml", "onerror", "bad()", "<iframe", "<script"))
