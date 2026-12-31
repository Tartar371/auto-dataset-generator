"""Validate and fetch snapshots without credentials or API calls to the sources."""
from __future__ import annotations

import copy
import math
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

_REPO = "https://raw.githubusercontent.com/Tartar371/auto-dataset-generator/main"
MAX_BYTES = 2 * 1024 * 1024
_REQUIRED = {"date", "generated_at", "status", "ok_collectors", "failed_collectors", "payloads"}


class SnapshotError(ValueError):
    """A network, format, or validation failure."""


class UnavailableSource(SnapshotError):
    """A requested collection was not available in the snapshot."""


def _day(value: str) -> str:
    if not isinstance(value, str):
        raise SnapshotError("date must be an ISO YYYY-MM-DD string")
    try:
        result = date.fromisoformat(value)
    except ValueError as exc:
        raise SnapshotError("date must be an ISO YYYY-MM-DD string") from exc
    if result.isoformat() != value:
        raise SnapshotError("date must use the canonical YYYY-MM-DD format")
    return value


def _stamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise SnapshotError("generated_at must be a timezone-aware timestamp")
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SnapshotError("invalid generated_at timestamp") from exc
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise SnapshotError("generated_at must include a timezone")
    return ts.astimezone(timezone.utc)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise SnapshotError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _bad_constant(value: str) -> Any:
    raise SnapshotError(f"non-finite JSON number: {value}")


def _validate_finite(value: Any) -> None:
    stack = [value]
    while stack:
        obj = stack.pop()
        if isinstance(obj, float) and not math.isfinite(obj):
            raise SnapshotError("non-finite JSON number")
        if isinstance(obj, dict):
            stack.extend(obj.values())
        elif isinstance(obj, list):
            stack.extend(obj)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Validated metadata and a private copy of the published JSON.

    Each named collector is explicitly successful or failed. Returning a
    partial snapshot never invents absent source data.
    """
    day: str
    generated_at: datetime
    status: str
    ok_collectors: tuple[str, ...]
    failed_collectors: tuple[str, ...]
    _data: dict[str, Any]

    @classmethod
    def parse(cls, value: Any, *, expected_day: str | None = None) -> "Snapshot":
        if not isinstance(value, dict) or not _REQUIRED.issubset(value):
            raise SnapshotError("snapshot missing required fields")
        day = _day(value["date"])
        if expected_day is not None and day != _day(expected_day):
            raise SnapshotError(f"expected snapshot {expected_day}, got {day}")
        generated_at = _stamp(value["generated_at"])
        status = value["status"]
        if status not in ("ok", "partial", "failed"):
            raise SnapshotError("invalid snapshot status")
        ok = value["ok_collectors"]
        failures = value["failed_collectors"]
        payloads = value["payloads"]
        if (not isinstance(ok, list) or any(not isinstance(x, str) or not x for x in ok)
                or len(set(ok)) != len(ok)):
            raise SnapshotError("invalid or duplicate successful collectors")
        if not isinstance(failures, list):
            raise SnapshotError("failed_collectors must be a list")
        failed: list[str] = []
        for failure in failures:
            if (not isinstance(failure, dict)
                    or not isinstance(failure.get("collector"), str)
                    or not failure["collector"]
                    or not isinstance(failure.get("error"), str)):
                raise SnapshotError("invalid failed collector")
            failed.append(failure["collector"])
        if len(set(failed)) != len(failed) or set(ok) & set(failed):
            raise SnapshotError("duplicate or conflicting collector status")
        if not isinstance(payloads, dict) or set(payloads) != set(ok):
            raise SnapshotError("payloads must match successful collectors")
        for name, payload in payloads.items():
            if not isinstance(payload, dict):
                raise SnapshotError(f"invalid payload: {name}")
            if "items" in payload:
                items = payload["items"]
                if not isinstance(items, list) or any(not isinstance(row, dict) for row in items):
                    raise SnapshotError(f"invalid items: {name}")
                if "count" in payload and (
                    type(payload["count"]) is not int or payload["count"] != len(items)
                ):
                    raise SnapshotError(f"count mismatch: {name}")
            if "fetched_at" in payload:
                _stamp(payload["fetched_at"])
        expected_status = "ok" if ok and not failed else "partial" if ok else "failed"
        if status != expected_status:
            raise SnapshotError("status conflicts with collector results")
        _validate_finite(value)
        return cls(day, generated_at, status, tuple(ok), tuple(failed), copy.deepcopy(value))

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    def source(self, name: str) -> dict[str, Any]:
        if name not in self.ok_collectors:
            state = "failed" if name in self.failed_collectors else "not present"
            raise UnavailableSource(f"collector {name!r}: {state} on {self.day}")
        return copy.deepcopy(self._data["payloads"][name])

    def records(self, name: str) -> list[dict[str, Any]]:
        """Return item records; scalar payloads such as FX use source()."""
        payload = self.source(name)
        if not isinstance(payload.get("items"), list):
            raise SnapshotError(f"collector {name!r} has no item records; use source()")
        return payload["items"]

    def require_complete(self) -> "Snapshot":
        if self.status != "ok":
            raise SnapshotError(f"{self.day}: {self.status}; failed {', '.join(self.failed_collectors)}")
        return self

    def age_seconds(self, *, now: datetime | None = None) -> float:
        now = now if now is not None else datetime.now(timezone.utc)
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise SnapshotError("now must include a timezone")
        return (now.astimezone(timezone.utc) - self.generated_at).total_seconds()


def _parse_bytes(raw: bytes, *, expected_day: str | None = None, max_bytes: int = MAX_BYTES) -> Snapshot:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= max_bytes:
        raise SnapshotError("snapshot is empty or exceeds size limit")
    try:
        data = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_bad_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise SnapshotError("invalid UTF-8 JSON snapshot") from exc
    return Snapshot.parse(data, expected_day=expected_day)


def load_snapshot(path: str | Path, *, expected_day: str | None = None) -> Snapshot:
    """Read a bounded local snapshot without any network requests."""
    try:
        with Path(path).open("rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except OSError as exc:
        raise SnapshotError(f"could not read snapshot: {exc}") from exc
    return _parse_bytes(raw, expected_day=expected_day)


def _read_http(url: str, timeout: float, max_bytes: int) -> bytes:
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "auto-dataset-snapshot-client/0.1",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            # Read at most one extra byte for a reliable bound.
            data = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise SnapshotError("snapshot not found") from exc
        raise SnapshotError(f"HTTP {exc.code} fetching snapshot") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SnapshotError(f"could not fetch snapshot: {exc}") from exc
    return data


class Client:
    """Fetch the public repository's existing artifacts. No source credentials.

    No automatic retries or background refresh; each call reads exactly
    one snapshot. Inject transport only for clients/tests with explicit control.
    """
    def __init__(
        self, *, timeout: float = 15.0,
        max_bytes: int = MAX_BYTES,
        transport: Callable[[str, float, int], bytes] = _read_http
    ):
        if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
            raise SnapshotError("timeout must be in (0, 120] seconds")
        if type(max_bytes) is not int or not 0 < max_bytes <= 32 * 1024 * 1024:
            raise SnapshotError("max_bytes must be a positive size of at most 32 MiB")
        self.timeout = timeout
        self.max_bytes = max_bytes
        self._transport = transport

    def latest(self, *, require_complete: bool = False) -> Snapshot:
        raw = self._transport(f"{_REPO}/docs/latest.json", self.timeout, self.max_bytes)
        out = _parse_bytes(raw, max_bytes=self.max_bytes)
        return out.require_complete() if require_complete else out

    def day(self, day: str, *, require_complete: bool = False) -> Snapshot:
        day = _day(day)
        raw = self._transport(f"{_REPO}/datasets/{day}/bundle.json", self.timeout, self.max_bytes)
        out = _parse_bytes(raw, expected_day=day, max_bytes=self.max_bytes)
        return out.require_complete() if require_complete else out
