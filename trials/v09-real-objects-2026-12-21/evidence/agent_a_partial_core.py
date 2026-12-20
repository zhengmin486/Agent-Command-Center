"""Core parsing, filtering and summary logic for logslice."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Iterable

LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")


class InputError(ValueError):
    """An input line is not a valid log record."""

    def __init__(self, line: int, detail: str) -> None:
        super().__init__(f"line {line}: {detail}")
        self.line = line
        self.detail = detail


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp and return it as a UTC datetime.

    Naive timestamps are interpreted as UTC.  ``Z`` is normalised to
    ``+00:00`` so that older Python versions accept it as well.
    """
    if not isinstance(value, str):
        raise ValueError("ts must be a string")
    text = value.strip()
    if not text:
        raise ValueError("ts must not be empty")
    if text[-1] in "Zz":
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_level(value: Any) -> str:
    """Validate a level and return its upper-case form."""
    if not isinstance(value, str):
        raise ValueError("level must be a string")
    normalized = value.upper()
    if normalized not in LEVELS:
        raise ValueError(f"unknown level: {value!r}")
    return normalized


def _reject_constant(value: str) -> None:
    # json.loads accepts NaN / Infinity by default, which is not valid JSON.
    raise ValueError(f"invalid JSON constant: {value}")


def parse_line(raw: str, line_no: int) -> dict[str, Any]:
    """Parse and validate one NDJSON line, returning the original object.

    The returned dict keeps the key insertion order from the input so that
    canonical output does not reorder fields.
    """
    try:
        record = json.loads(raw, parse_constant=_reject_constant)
    except ValueError as exc:
        raise InputError(line_no, f"invalid JSON: {exc}") from exc
    if not isinstance(record, dict):
        raise InputError(line_no, "record must be a JSON object")
    for field in ("ts", "level", "message"):
        if field not in record:
            raise InputError(line_no, f"missing required field: {field!r}")
    try:
        parse_timestamp(record["ts"])
    except ValueError as exc:
        raise InputError(line_no, f"invalid ts: {exc}") from exc
    try:
        parse_level(record["level"])
    except ValueError as exc:
        raise InputError(line_no, f"invalid level: {exc}") from exc
    if not isinstance(record["message"], str):
        raise InputError(line_no, "invalid message: must be a string")
    return record


def _as_utc(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return parse_timestamp(value)


def filter_records(
    records: Iterable[dict[str, Any]],
    *,
    level: str | None = None,
    since: str | datetime | None = None,
    until: str | datetime | None = None,
    contains: str | None = None,
) -> Iterable[dict[str, Any]]:
    """Yield records matching all supplied filters."""
    wanted_level = parse_level(level) if level is not None else None
    lower = _as_utc(since)
    upper = _as_utc(until)

    for record in records:
        if wanted_level is not None and parse_level(record["level"]) != wanted_level:
            continue
        if lower is not None or upper is not None:
            ts = parse_timestamp(record["ts"])
            if lower is not None and ts < lower:
                continue
            if upper is not None and ts > upper:
                continue
        if contains is not None and contains not in record["message"]:
            continue
        yield record


def summarize(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Return {"by_level": {...}, "total": N} for already-filtered records."""
    by_level = {name: 0 for name in LEVELS}
    total = 0
    for record in records:
        by_level[parse_level(record["level"])] += 1
        total += 1
    return {"by_level": by_level, "total": total}


def canonical_json(value: Any) -> str:
    """Serialize with compact separators and unescaped non-ASCII characters."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
