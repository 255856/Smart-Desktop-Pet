"""提醒用户留意常见敏感内容，不把启发式判断当作隐私保证。"""
import re

_SENSITIVE = re.compile(
    r"密码|口令|密钥|验证码|身份证|银行卡|家庭住址|病历|诊断|护照|支付码|"
    r"pass(?:word|phrase)|api[_ -]?key|access[_ -]?token|sk-[\w-]{12,}|"
    r"(?<!\d)(?:1[3-9]\d{9}|\d{15,19}|\d{17}[xX])(?!\d)|"
    r"[\w.+-]{1,64}@[\w.-]{1,255}\.\w+", re.I)


def sensitive_memory(text):
    return bool(_SENSITIVE.search(str(text)))
