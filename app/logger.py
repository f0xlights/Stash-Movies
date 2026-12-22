"""Log ring buffer and task tracker. Both are kept in /config, so they survive a restart."""

from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_lock = threading.Lock()
_logs: deque[dict[str, Any]] = deque(maxlen=500)
_tasks: deque[dict[str, Any]] = deque(maxlen=50)
_task_seq = 0
_log_file: Path | None = None
_task_file: Path | None = None
_log_writes = 0
SHOW_FINISHED_SECONDS = 60


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def persist_to(config_dir: Path) -> None:
    """Load earlier logs and tasks, and keep writing them to config_dir."""
    global _log_file, _task_file, _task_seq
    with _lock:
        _log_file = config_dir / "logs.jsonl"
        _task_file = config_dir / "tasks.json"
        try:
            for line in _log_file.read_text(encoding="utf-8").splitlines()[-500:]:
                _logs.appendleft(json.loads(line))
        except (OSError, ValueError):
            pass
        try:
            for task in reversed(json.loads(_task_file.read_text(encoding="utf-8"))):
                if task["status"] == "running":
                    task.update(status="interrupted", finished_at=_ts())
                _tasks.appendleft(task)
                _task_seq = max(_task_seq, task["id"])
        except (OSError, ValueError, KeyError):
            pass
        _write_logs()


def _write_logs() -> None:
    if _log_file:
        try:
            _log_file.write_text("".join(json.dumps(e) + "\n" for e in reversed(_logs)), encoding="utf-8")
        except OSError:
            pass


def _write_tasks() -> None:
    if _task_file:
        try:
            tmp = _task_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(list(_tasks)), encoding="utf-8")
            tmp.replace(_task_file)
        except OSError:
            pass


def log(level: str, component: str, message: str) -> None:
    global _log_writes
    entry = {
        "time": _ts(),
        "level": level.upper(),
        "component": component,
        "message": str(message),
    }
    with _lock:
        _logs.appendleft(entry)
        _log_writes += 1
        if _log_file and _log_writes % 1000 == 0:
            _write_logs()  # drops the entries that no longer fit
        elif _log_file:
            try:
                with open(_log_file, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")
            except OSError:
                pass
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
        _write_logs()


def start_task(name: str, detail: str = "", total: int = 0, cancellable: bool = False) -> int:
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
                "done": 0,
                "total": total,
                "cancellable": cancellable,
                "started_at": _ts(),
                "finished_at": "",
            }
        )
        _write_tasks()
    log("INFO", "task", f"Started: {name}" + (f" — {detail}" if detail else ""))
    return tid


def update_task(task_id: int, **values: Any) -> None:
    """Change the progress of a running task: done, total or detail."""
    with _lock:
        for t in _tasks:
            if t["id"] == task_id and t["status"] == "running":
                t.update(values)
                break


def finish_task(task_id: int, status: str = "done", detail: str = "") -> None:
    name = ""
    with _lock:
        for t in _tasks:
            if t["id"] == task_id:
                name = t["name"]
                t["status"] = status
                t["detail"] = detail or t["detail"]
                t["finished_at"] = _ts()
                break
        _write_tasks()
    lvl = "ERROR" if status == "error" else "INFO"
    log(lvl, "task", f"{name} {status}" + (f" — {detail}" if detail else ""))


def visible_tasks() -> list[dict[str, Any]]:
    """Running tasks, those that finished a moment ago, and errors the user has not dismissed."""
    now = datetime.now(timezone.utc)

    def _shown(task: dict[str, Any]) -> bool:
        if task["status"] in ("running", "error"):
            return True
        finished = datetime.strptime(task["finished_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return (now - finished).total_seconds() < SHOW_FINISHED_SECONDS

    return [t for t in get_tasks() if _shown(t)]


def dismiss_task(task_id: int) -> bool:
    """Remove a finished task from the list. Its result stays in the logs."""
    with _lock:
        for t in _tasks:
            if t["id"] == task_id and t["status"] != "running":
                _tasks.remove(t)
                _write_tasks()
                return True
    return False


def get_tasks(limit: int = 30) -> list[dict[str, Any]]:
    with _lock:
        return [dict(t) for t in list(_tasks)[:limit]]
