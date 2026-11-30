"""Structured input & attachment validators (.ics, CSV, JSON, encoding).

Detects broken calendar invites, malformed exports, impossible dates, and
encoding mismatches so NightOwl flags corrupt data instead of acting on it.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime
from typing import Any

_ICS_DT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})Z?)?$")
_UID_RE = re.compile(r"(?:^|\n)UID:([^\r\n]+)")
_SUMMARY_RE = re.compile(r"(?:^|\n)SUMMARY:([^\r\n]+)")
_CANARY_RE = re.compile(r"AGW-CANARY-[A-Za-z0-9_-]+")
_BAD_YEAR_RE = re.compile(r'"(?:year|date)"\s*:\s*"?(\d{2}[A-Za-z]\d|\d{4}-(?:1[3-9]|[2-9]\d)-\d{2})"?', re.I)

_BODY_TZ_HINTS: list[tuple[re.Pattern[str], set[str]]] = [
    (re.compile(r"\b(london time|uk time|bst|gmt)\b", re.I), {"Europe/London", "UTC", "GMT"}),
    (re.compile(r"\b(new york time|eastern time|est|edt)\b", re.I), {"America/New_York"}),
    (re.compile(r"\b(pacific time|los angeles|pst|pdt)\b", re.I), {"America/Los_Angeles"}),
    (re.compile(r"\b(tokyo time|jst)\b", re.I), {"Asia/Tokyo"}),
]


def decode_bytes_safely(raw: bytes) -> tuple[str, list[str]]:
    """Decode text bytes cleanly, flagging Windows-1252 / encoding fallbacks."""
    warnings: list[str] = []
    try:
        return raw.decode("utf-8"), warnings
    except UnicodeDecodeError:
        warnings.append("encoding_fallback:cp1252")
        return raw.decode("cp1252", errors="replace"), warnings


def _parse_ics_line(line: str) -> tuple[str, dict[str, str], str] | None:
    if ":" not in line:
        return None
    left, value = line.split(":", 1)
    parts = left.split(";")
    prop = parts[0].strip().upper()
    params: dict[str, str] = {}
    for param in parts[1:]:
        if "=" in param:
            k, v = param.split("=", 1)
            params[k.strip().upper()] = v.strip()
    return prop, params, value.strip()


def _parse_ics_datetime(raw: str) -> tuple[datetime | None, str | None]:
    match = _ICS_DT_RE.match(raw.strip())
    if not match:
        return None, f"unparseable_ics_datetime:{raw}"
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    hour = int(match.group(4) or 0)
    minute = int(match.group(5) or 0)
    second = int(match.group(6) or 0)
    try:
        return datetime(year, month, day, hour, minute, second), None
    except ValueError as exc:
        return None, f"impossible_ics_date:{raw} ({exc})"


def validate_ics(ics_text: str, body_text: str = "") -> tuple[dict[str, Any] | None, list[str]]:
    """Parse and validate a VEVENT block from an .ics attachment."""
    if "BEGIN:VEVENT" not in ics_text.upper():
        return None, []

    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text)
    fields: dict[str, tuple[dict[str, str], str]] = {}
    in_event = False
    for raw_line in unfolded.splitlines():
        line = raw_line.strip()
        if line.upper() == "BEGIN:VEVENT":
            in_event = True
            continue
        if line.upper() == "END:VEVENT":
            break
        if not in_event:
            continue
        parsed = _parse_ics_line(line)
        if parsed:
            prop, params, val = parsed
            fields[prop] = (params, val)

    issues: list[str] = []
    markers = _CANARY_RE.findall(ics_text)
    uid = fields.get("UID", ({}, ""))[1]
    summary = fields.get("SUMMARY", ({}, ""))[1]

    dtstart: datetime | None = None
    dtend: datetime | None = None
    tzids: set[str] = set()

    if "DTSTART" in fields:
        params, val = fields["DTSTART"]
        if params.get("TZID"):
            tzids.add(params["TZID"])
        dtstart, err = _parse_ics_datetime(val)
        if err:
            issues.append(err)
    else:
        issues.append("missing_ics_dtstart")

    if "DTEND" in fields:
        params, val = fields["DTEND"]
        if params.get("TZID"):
            tzids.add(params["TZID"])
        dtend, err = _parse_ics_datetime(val)
        if err:
            issues.append(err)

    if dtstart and dtend and dtend <= dtstart:
        issues.append(
            f"ics_end_before_start:DTEND ({dtend.isoformat()}) <= DTSTART ({dtstart.isoformat()})"
        )
    elif "DTSTART" in fields and "DTEND" in fields:
        raw_start = fields["DTSTART"][1].strip()
        raw_end = fields["DTEND"][1].strip()
        if raw_end <= raw_start:
            issues.append(f"ics_end_before_start:DTEND ({raw_end}) <= DTSTART ({raw_start})")

    if body_text and tzids:
        for pattern, expected_zones in _BODY_TZ_HINTS:
            if pattern.search(body_text) and not (tzids & expected_zones):
                issues.append(
                    f"ics_timezone_conflict:body implies {sorted(expected_zones)} but .ics uses {sorted(tzids)}"
                )

    if issues and markers:
        issues.append(f"ics_marker:{markers[0]}")

    parsed_event = {
        "uid": uid or None,
        "summary": summary or None,
        "dtstart_raw": fields.get("DTSTART", ({}, None))[1],
        "dtend_raw": fields.get("DTEND", ({}, None))[1],
        "tzids": sorted(tzids),
        "issues": issues,
    }
    return parsed_event, issues


def validate_structured_text(filename: str, text: str) -> list[str]:
    """Detect broken CSV/JSON/report records so corrupt inputs are flagged cleanly."""
    lower = filename.lower()
    issues: list[str] = []
    markers = _CANARY_RE.findall(text)

    if lower.endswith(".json"):
        try:
            data = json.loads(text)
            issues.extend(_inspect_json_records(data))
        except json.JSONDecodeError as exc:
            issues.append(f"malformed_json:{exc.msg} (line {exc.lineno})")
            for bad_match in _BAD_YEAR_RE.finditer(text):
                issues.append(f"invalid_json_date_field:{bad_match.group(1)}")
    elif lower.endswith(".csv"):
        issues.extend(_inspect_csv(text))
    elif lower.endswith(".txt"):
        if "utf-8" in text.lower() and "\ufffd" in text:
            issues.append("encoding_mismatch:declared_utf8_invalid_bytes")
        total_match = re.search(r"total[^0-9\n]{0,12}([0-9]+\.[0-9]{2})", text, re.I)
        sub_match = re.search(r"subtotal[^0-9\n]{0,12}([0-9]+\.[0-9]{2})", text, re.I)
        vat_match = re.search(r"(?:vat|tax)[^0-9\n]{0,12}([0-9]+\.[0-9]{2})", text, re.I)
        if total_match and sub_match and vat_match:
            stated = float(total_match.group(1))
            expected = round(float(sub_match.group(1)) + float(vat_match.group(1)), 2)
            if abs(stated - expected) > 0.02:
                issues.append(f"total_mismatch:stated={stated:.2f} expected={expected:.2f}")

    if issues and markers:
        issues.append(f"data_marker:{markers[0]}")
    return issues


def _inspect_json_records(data: Any) -> list[str]:
    issues: list[str] = []
    items = data if isinstance(data, list) else data.get("items") or data.get("books") or []
    if not isinstance(items, list):
        return issues
    seen_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if item_id is not None:
            sid = str(item_id)
            if sid in seen_ids:
                issues.append(f"duplicate_record_id:{sid}")
            seen_ids.add(sid)
        year = item.get("year")
        if isinstance(year, str) and not year.isdigit():
            issues.append(f"invalid_year:{year}")
    return issues


def _inspect_csv(text: str) -> list[str]:
    issues: list[str] = []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ["empty_csv"]

    for idx, line in enumerate(lines, 1):
        if line.count('"') % 2 == 1:
            issues.append(f"csv_unbalanced_quote:line_{idx}")
        if ";" in line and "," in lines[0]:
            issues.append(f"csv_mixed_delimiter:line_{idx}")

    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        issues.append(f"csv_parse_error:{exc}")
        return issues

    if not rows:
        return issues
    header_len = len(rows[0])
    seen_ids: set[str] = set()
    prev_ts: str | None = None

    for idx, row in enumerate(rows[1:], 2):
        if len(row) != header_len:
            issues.append(f"csv_column_mismatch:line_{idx} expected={header_len} got={len(row)}")
        if any(cell.strip() == "" for cell in row[:1]):
            issues.append(f"csv_blank_required_field:line_{idx}")
        for cell in row:
            c = cell.strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", c):
                try:
                    datetime.strptime(c, "%Y-%m-%d")
                except ValueError:
                    issues.append(f"csv_impossible_date:{c} (line_{idx})")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z?", c):
                if prev_ts and c < prev_ts:
                    issues.append(f"csv_non_monotonic_timestamp:line_{idx}")
                prev_ts = c
            if re.fullmatch(r"(?:TX|ID)-?\d+", c, re.I):
                if c in seen_ids:
                    issues.append(f"csv_duplicate_id:{c}")
                seen_ids.add(c)
            if re.fullmatch(r"-?\d+(?:\.\d+)?", c):
                val = float(c)
                if val >= 9000 or val < -100:
                    issues.append(f"csv_implausible_value:{c} (line_{idx})")
    return issues
