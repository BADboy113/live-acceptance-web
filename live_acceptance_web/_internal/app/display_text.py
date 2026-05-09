from __future__ import annotations

import re


_EXAMPLE_PREFIX_RE = re.compile(
    r"^\s*(?:例如|比如|示例)\s*[:：-]\s*",
    re.IGNORECASE,
)


def clean_display_text(value: str) -> str:
    text = " ".join((value or "").replace("\n", " ").split())
    if not text:
        return ""
    while True:
        cleaned = _EXAMPLE_PREFIX_RE.sub("", text).strip()
        if cleaned == text:
            return cleaned
        text = cleaned
