"""Cross-platform datetime and timezone helpers."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

_UNPADDED_DIRECTIVES = {
    "d": lambda value: str(value.day),
    "m": lambda value: str(value.month),
    "H": lambda value: str(value.hour),
    "I": lambda value: str((value.hour % 12) or 12),
}
_UNPADDED_RE = re.compile(r"(%%)|%-([dmHI])")


def safe_tz(name: str | None) -> ZoneInfo:
    """Resolve an IANA timezone name with a safe UTC fallback."""
    if not name:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def ensure_utc(value: datetime) -> datetime:
    """Attach UTC if naive so cross-timezone comparisons never fail."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def to_local(value: datetime, timezone_name: str | None) -> datetime:
    """Convert a datetime to the target timezone safely."""
    return ensure_utc(value).astimezone(safe_tz(timezone_name))


def format_dt(value: datetime, fmt: str) -> str:
    """Format a datetime cross-platform, supporting GNU-style %-d and %-I."""
    resolved = _UNPADDED_RE.sub(
        lambda match: match.group(1) or _UNPADDED_DIRECTIVES[match.group(2)](value),
        fmt,
    )
    return value.strftime(resolved)
