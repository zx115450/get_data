"""Mask recognizable contact details and credentials before transfer or diagnostic storage."""
import re

# Keep phone masking contextual: an eleven-digit integer is a valid contest constraint.
_PHONE = re.compile(r"((?:手机号?|电话|phone|mobile)[：:\s=]*)(?:\+?86[- ]?)?1[3-9][0-9]{9}(?![0-9])", re.I)
_EMAIL = re.compile(r"(?<![a-zA-Z0-9._%+-])[a-zA-Z0-9._%+-]{1,64}@[a-zA-Z0-9.-]{1,190}\.[A-Za-z]{2,24}(?![A-Za-z])")
_KEY = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{15,}|gds_[A-Za-z0-9_-]{43})(?![A-Za-z0-9_-])")
_BEARER = re.compile(r"(\bBearer[ \t]+)[A-Za-z0-9._~+/-]{12,}=*", re.I)
_ASSIGNMENT = re.compile(r"""(\b(?:api[_-]?key|access[_-]?token|password)["']?[ \t]*[:=][ \t]*["']?)[a-z0-9._~+/-]{6,}""", re.I)
_PRIVATE_KEY = re.compile(r"-----BEGIN ([A-Z ]*PRIVATE KEY)-----.*?(?:-----END \1-----|\Z)", re.S)


def redact_sensitive_text(text: str) -> str:
    text = _PRIVATE_KEY.sub("[私钥已隐藏]", text)
    text = _BEARER.sub(r"\1[凭证已隐藏]", text)
    text = _ASSIGNMENT.sub(r"\1[凭证已隐藏]", text)
    text = _KEY.sub("[凭证已隐藏]", text)
    text = _EMAIL.sub("[邮箱已隐藏]", text)
    return _PHONE.sub(r"\1[电话已隐藏]", text)
