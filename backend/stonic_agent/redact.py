import json
import logging
import re

_PATTERNS = [
    re.compile(r"(?i)(authorization\"?\s*[:=]\s*\"?)(bearer\s+)?[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"nvapi-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{12,}"),
    re.compile(r"\btvly-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password|cookie)(\"?\s*[:=]\s*\"?)[^\s\",;}]{6,}"),
    re.compile(r"\b[a-f0-9]{48,}\b"),
]

def redact(text: str) -> str:
    for p in _PATTERNS:
        if p.groups >= 2:
            text = p.sub(lambda m: m.group(1) + ("[REDACTED]" if m.re.groups < 2 else m.group(2) + "[REDACTED]"), text)
        elif p.groups == 1:
            text = p.sub(lambda m: m.group(1) + "[REDACTED]", text)
        else:
            text = p.sub("[REDACTED]", text)
    return text

def redact_obj(obj):
    return json.loads(redact(json.dumps(obj, default=str)))

def contains_secret(text: str) -> bool:
    return redact(text) != text

class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True
