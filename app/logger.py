"""Lightweight in-memory ring-buffer logger and task tracker for StashMovies Lite."""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any

_lock = threading.Lock()
_logs: deque[dict[str, Any]] = deque(maxlen=500)
_tasks: deque[dict[str, Any]] = deque(maxlen=50)
_task_seq = 0


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def log(level: str, component: str, message: str) -> None:
    entry = {
        "time": _ts(),
        "level": level.upper(),
        "component": component,
        "message": str(message),
    }
    with _lock:
        _logs.appendleft(entry)
    print(f"[{entry['time']}] [{entry['level']}] [{component}] {entry['message']}", flush=True)


def get_logs(level: str = "ALL", limit: int = 200) -> list[dict[str, Any]]:
    lvl = level.upper()
    with _lock:
        items = list(_logs)
    if lvl != "ALL":
        items = [e for e in items if e["level"] == lvl]
    return items[:limit]


def clear_logs() -> None:
    with _lock:
        _logs.clear()


def start_task(name: str, detail: str = "") -> int:
    global _task_seq
    with _lock:
        _task_seq += 1
        tid = _task_seq
        _tasks.appendleft(
            {
                "id": tid,
                "name": name,
                "status": "running",
                "detail": detail,
                "started_at": _ts(),
                "finished_at": "",
            }
        )
    log("INFO", "task", f"Started: {name}" + (f" — {detail}" if detail else ""))
    return tid


def finish_task(task_id: int, status: str = "done", detail: str = "") -> None:
    with _lock:
        for t in _tasks:
            if t["id"] == task_id:
                t["status"] = status
                t["detail"] = detail or t["detail"]
                t["finished_at"] = _ts()
                break
    lvl = "ERROR" if status == "error" else "INFO"
    log(lvl, "task", f"Task #{task_id} {status}" + (f" — {detail}" if detail else ""))


def get_tasks(limit: int = 30) -> list[dict[str, Any]]:
    with _lock:
        return list(_tasks)[:limit]
