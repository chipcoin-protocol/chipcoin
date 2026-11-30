"""Opt-in, bounded aggregate diagnostics for local P0 investigations."""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar


# Integers only. No frame or message object is retained by these contexts.
INBOUND_FRAME_BYTES: ContextVar[int | None] = ContextVar("chipcoin_p0_inbound_frame_bytes", default=None)
BROADCAST_SCOPE: ContextVar[bool] = ContextVar("chipcoin_p0_broadcast_scope", default=False)


class DiagnosticProbe:
    """Fixed-size counters; never retains peers, payloads or response bodies."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active_http = 0
        self._values: dict[str, int | float] = {}
        self._payload_counts = {"inbound": 0, "outbound": 0}
        self._payload_bytes = {"inbound": 0, "outbound": 0}
        self._broadcast_active = 0
        self._broadcast_frame_bytes = 0
        # Exact inbound wire-frame bytes for at most 1024 retained orphans.
        self._orphan_wire_bytes: dict[str, int] = {}
        self._orphan_limit = 1024

    def _observe(self, prefix: str, duration_ms: float) -> None:
        with self._lock:
            self._values[prefix + '_count'] = int(self._values.get(prefix + '_count', 0)) + 1
            self._values[prefix + '_ms_total'] = float(self._values.get(prefix + '_ms_total', 0.0)) + duration_ms
            self._values[prefix + '_ms_max'] = max(float(self._values.get(prefix + '_ms_max', 0.0)), duration_ms)

    def sqlite_query(self, duration_ms: float, rows: int = 0) -> None:
        with self._lock:
            self._values['sqlite_count'] = int(self._values.get('sqlite_count', 0)) + 1
            self._values['sqlite_ms_total'] = float(self._values.get('sqlite_ms_total', 0)) + duration_ms
            self._values['sqlite_ms_max'] = max(float(self._values.get('sqlite_ms_max', 0)), duration_ms)
            self._values['sqlite_rows_total'] = int(self._values.get('sqlite_rows_total', 0)) + rows
            self._values['sqlite_rows_max'] = max(int(self._values.get('sqlite_rows_max', 0)), rows)

    def scheduler_iteration(self, duration_ms: float) -> None:
        self._observe('scheduler', duration_ms)

    def event_loop_lag(self, duration_ms: float) -> None:
        with self._lock:
            self._values['loop_lag_ms_max'] = max(float(self._values.get('loop_lag_ms_max', 0.0)), duration_ms)

    def http_start(self) -> None:
        with self._lock:
            self._active_http += 1
            self._values['http_active_max'] = max(int(self._values.get('http_active_max', 0)), self._active_http)

    def http_end(self, duration_ms: float = 0.0) -> None:
        with self._lock:
            self._active_http = max(0, self._active_http - 1)
            self._values['http_duration_count'] = int(self._values.get('http_duration_count', 0)) + 1
            self._values['http_duration_ms_total'] = float(self._values.get('http_duration_ms_total', 0.0)) + duration_ms
            self._values['http_duration_ms_max'] = max(float(self._values.get('http_duration_ms_max', 0.0)), duration_ms)

    def http_response(self, size: int) -> None:
        with self._lock:
            self._values['http_response_count'] = int(self._values.get('http_response_count', 0)) + 1
            self._values['http_response_bytes_total'] = int(self._values.get('http_response_bytes_total', 0)) + size
            self._values['http_response_bytes_max'] = max(int(self._values.get('http_response_bytes_max', 0)), size)

    def payload_start(self, direction: str, size: int, *, broadcast: bool = False) -> None:
        with self._lock:
            self._payload_counts[direction] += 1
            self._payload_bytes[direction] += size
            key = direction + '_payload_bytes_peak'
            self._values[key] = max(int(self._values.get(key, 0)), self._payload_bytes[direction])
            if broadcast:
                self._broadcast_frame_bytes += size
                self._values['broadcast_frame_bytes_peak'] = max(
                    int(self._values.get('broadcast_frame_bytes_peak', 0)), self._broadcast_frame_bytes,
                )

    def payload_end(self, direction: str, size: int, *, broadcast: bool = False) -> None:
        with self._lock:
            self._payload_counts[direction] = max(0, self._payload_counts[direction] - 1)
            self._payload_bytes[direction] = max(0, self._payload_bytes[direction] - size)
            if broadcast:
                self._broadcast_frame_bytes = max(0, self._broadcast_frame_bytes - size)

    def broadcast_start(self, item_count: int) -> None:
        with self._lock:
            self._broadcast_active += 1
            self._values['broadcast_count'] = int(self._values.get('broadcast_count', 0)) + 1
            self._values['broadcast_items_total'] = int(self._values.get('broadcast_items_total', 0)) + item_count
            self._values['broadcast_active_peak'] = max(
                int(self._values.get('broadcast_active_peak', 0)), self._broadcast_active,
            )

    def broadcast_end(self) -> None:
        with self._lock:
            self._broadcast_active = max(0, self._broadcast_active - 1)

    def orphan_remember(self, block_hash: str, wire_bytes: int | None) -> None:
        if wire_bytes is None:
            return
        with self._lock:
            if block_hash in self._orphan_wire_bytes or len(self._orphan_wire_bytes) < self._orphan_limit:
                self._orphan_wire_bytes[block_hash] = wire_bytes

    def orphan_forget(self, block_hash: str) -> None:
        with self._lock:
            self._orphan_wire_bytes.pop(block_hash, None)

    def snapshot(self) -> dict[str, int | float]:
        with self._lock:
            result = dict(self._values)
            result['http_active_now'] = self._active_http
            result['broadcast_active_now'] = self._broadcast_active
            result['broadcast_frame_bytes_now'] = self._broadcast_frame_bytes
            for direction in ('inbound', 'outbound'):
                result[direction + '_payload_count_now'] = self._payload_counts[direction]
                result[direction + '_payload_bytes_now'] = self._payload_bytes[direction]
            result['orphan_wire_count_tracked'] = len(self._orphan_wire_bytes)
            result['orphan_wire_bytes_tracked'] = sum(self._orphan_wire_bytes.values())
            self._values.clear()
            return result


PROBE = DiagnosticProbe() if os.getenv('CHIPCOIN_P0_DIAGNOSTICS') == '1' else None


@contextmanager
def broadcast_scope(item_count: int):
    """Mark only this task's already-encoded outbound frames as broadcast work."""

    if PROBE is None:
        yield
        return
    recorded = False
    try:
        PROBE.broadcast_start(item_count)
        recorded = True
    except Exception:  # noqa: BLE001 - diagnostics cannot affect broadcasts
        pass
    token = BROADCAST_SCOPE.set(True)
    try:
        yield
    finally:
        BROADCAST_SCOPE.reset(token)
        if recorded:
            try:
                PROBE.broadcast_end()
            except Exception:  # noqa: BLE001 - diagnostics cannot affect broadcasts
                pass
