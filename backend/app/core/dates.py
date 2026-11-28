"""Cross-platform datetime formatting helpers."""

from __future__ import annotations

import re
from datetime import datetime

_UNPADDED_DIRECTIVES = {
    "d": lambda value: str(value.day),
    "m": lambda value: str(value.month),
    "H": lambda value: str(value.hour),
    "I": lambda value: str((value.hour % 12) or 12),
}
_UNPADDED_RE = re.compile(r"(%%)|%-([dmHI])")


def format_dt(value: datetime, fmt: str) -> str:
    """Format a datetime cross-platform, supporting GNU-style %-d and %-I."""
    resolved = _UNPADDED_RE.sub(
        lambda match: match.group(1) or _UNPADDED_DIRECTIVES[match.group(2)](value),
        fmt,
    )
    return value.strftime(resolved)
