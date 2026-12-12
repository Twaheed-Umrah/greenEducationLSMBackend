import re

_PATTERNS = [
    (re.compile(r"(?i)(password|passwd|secret|token|otp|authorization|api[_-]?key|signature)(['\"]?\s*[:=]\s*['\"]?)([^\s'\",}&]+)"), r"\1\2[REDACTED]"),
    (re.compile(r"(?i)bearer\s+[a-z0-9._\-]+"), "Bearer [REDACTED]"),
    (re.compile(r"\b\d{9,18}\b"), "[NUM]"),  # long digit runs (bank/account numbers)
]


def redact(text: str) -> str:
    for rx, rep in _PATTERNS:
        text = rx.sub(rep, text)
    return text


class RedactionFilter:
    """Logging filter: scrubs secrets/OTPs/tokens/long numbers from every record before it is emitted."""

    def filter(self, record):
        try:
            record.msg = redact(record.getMessage())
            record.args = ()
        except Exception:
            pass
        return True
