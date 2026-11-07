"""Structured (JSON) logging with secret redaction, built on standard logging."""
from __future__ import annotations

import json
import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Optional

_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*\S+"),
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
]


def redact_secrets(text: str) -> str:
    """Secrets only (API keys, key=value credentials); leaves e-mail-like text such as ssh remotes alone."""
    for pat in _PATTERNS[:2]:
        text = pat.sub("[REDACTED]", text)
    return text


def redact(text: str) -> str:
    for pat in _PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text


# Any value stored under a key whose NAME says it is a credential is replaced whatever the value looks like.
_SENSITIVE_KEY = re.compile(r"(?i)(pass(word|phrase|wd)?|secret|api[_-]?key|(access|refresh|auth|id|bearer)[_-]?token|"
                            r"^token$|bearer|authorization|credential|private[_-]?key|pw[_-]?hash|^salt$|session[_-]?id|cookie)")


def is_sensitive_key(key: Any) -> bool:
    return isinstance(key, str) and bool(_SENSITIVE_KEY.search(key))


def redact_obj(obj: Any) -> Any:
    """Recursively redact strings inside dicts/lists (used for audit details). Values under credential-like KEYS are replaced
    entirely; other strings go through the secret/e-mail patterns."""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: ("[REDACTED]" if is_sensitive_key(k) and v not in (None, "", False) else redact_obj(v))
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update({k: ("[REDACTED]" if is_sensitive_key(k) else redact(str(v))) for k, v in extra.items()})
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = "INFO", log_dir: Optional[Path] = None) -> logging.Logger:
    logger = logging.getLogger("studioos")
    logger.setLevel(level.upper())
    for h in list(logger.handlers):
        h.close()
    logger.handlers.clear()
    logger.propagate = False
    fmt = JsonFormatter()
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(log_dir / "studioos.log", maxBytes=1_000_000,
                                 backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    return logger
