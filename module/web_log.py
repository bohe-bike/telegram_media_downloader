"""In-memory ring buffer and SSE hub for streaming runtime logs to the Web HUD."""
import logging
import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional

from loguru import logger as loguru_logger

MAX_LOG_ENTRIES = 1000

_lock = threading.Lock()
_cond = threading.Condition(_lock)
_buffer: Deque[Dict] = deque(maxlen=MAX_LOG_ENTRIES)
_seq = 0
_sink_installed = False
_sink_id: Optional[int] = None


def append_log(level: str, message: str, module: str = "", ts: Optional[float] = None) -> dict:
    """Append a structured log record to the ring buffer and notify SSE waiters."""
    global _seq
    now = ts if ts is not None else time.time()
    entry_level = (level or "INFO").upper()
    text = (message or "").rstrip("\r\n")
    if not text:
        return {}
    with _cond:
        _seq += 1
        entry = {
            "seq": _seq,
            "ts": now,
            "time": time.strftime("%H:%M:%S", time.localtime(now)),
            "level": entry_level,
            "module": module or "",
            "message": text,
        }
        _buffer.append(entry)
        _cond.notify_all()
        return entry


def _loguru_sink(message) -> None:
    record = message.record
    append_log(
        level=record["level"].name,
        message=record["message"],
        module=f"{record['name']}:{record['function']}",
        ts=record["time"].timestamp(),
    )


class _StdlibBridgeHandler(logging.Handler):
    """Forward standard logging records (e.g. organizer/app warnings) into the HUD buffer."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("werkzeug"):
            return
        try:
            msg = self.format(record)
            append_log(
                level=record.levelname,
                message=msg,
                module=record.name,
                ts=record.created,
            )
        except Exception:
            pass


_stdlib_handler: Optional[_StdlibBridgeHandler] = None


def install_log_sink() -> None:
    """Install loguru + stdlib sinks once so all runtime logs flow to the Web console."""
    global _sink_installed, _sink_id, _stdlib_handler
    with _lock:
        if _sink_installed:
            return
        _sink_id = loguru_logger.add(_loguru_sink, level="DEBUG")
        root_logger = logging.getLogger()
        _stdlib_handler = _StdlibBridgeHandler()
        _stdlib_handler.setLevel(logging.INFO)
        root_logger.addHandler(_stdlib_handler)
        _sink_installed = True


def get_logs(
    *,
    limit: int = 200,
    level: str = "",
    query: str = "",
    after_seq: int = 0,
) -> Dict:
    """Query buffered log records with optional level, keyword, and cursor filters."""
    limit = max(1, min(int(limit or 200), MAX_LOG_ENTRIES))
    level_filter = (level or "").strip().upper()
    q = (query or "").strip().casefold()

    with _lock:
        latest_seq = _seq
        items = list(_buffer)

    filtered: List[Dict] = []
    for item in items:
        if after_seq and item["seq"] <= after_seq:
            continue
        if level_filter and level_filter != "ALL" and item["level"] != level_filter:
            continue
        if q and q not in item["message"].casefold() and q not in item["module"].casefold():
            continue
        filtered.append(item)

    if len(filtered) > limit:
        filtered = filtered[-limit:]

    return {
        "logs": filtered,
        "latest_seq": latest_seq,
    }


def wait_for_logs(after_seq: int, timeout: float = 15.0) -> List[Dict]:
    """Block until logs newer than ``after_seq`` arrive or timeout expires."""
    with _cond:
        if _seq <= after_seq:
            _cond.wait(timeout=timeout)
        if _seq <= after_seq:
            return []
        return [item for item in _buffer if item["seq"] > after_seq]


def clear_logs() -> None:
    """Clear the in-memory log ring buffer."""
    with _lock:
        _buffer.clear()
