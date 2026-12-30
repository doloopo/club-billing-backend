"""用量同步的设置与运行状态（data/sync.json）。

settings 与 lastRun 持久化；progress / running 是运行时状态，不落盘。
原子写复用 store.atomic_write，锁保证后台线程与管理端请求并发安全。
"""

import json
import threading
from pathlib import Path

from .store import atomic_write

__all__ = ["SyncState", "DEFAULT_SETTINGS"]

DEFAULT_SETTINGS = {
    "autoEnabled": False,
    "intervalMinutes": 30,
    "days": 10,
    "noNewCycle": False,
}


def clamp_settings(raw):
    """白名单 + 范围收敛：间隔最小 5 分钟，天数 1–31。"""
    def as_int(value, fallback):
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback
    return {
        "autoEnabled": bool(raw.get("autoEnabled")),
        "intervalMinutes": max(5, min(1440, as_int(raw.get("intervalMinutes"), 30))),
        "days": max(1, min(31, as_int(raw.get("days"), 10))),
        "noNewCycle": bool(raw.get("noNewCycle")),
    }


class SyncState:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "sync.json"
        self._lock = threading.RLock()
        self._settings = dict(DEFAULT_SETTINGS)
        self._last_run = None
        self._progress = None
        self._running = False
        self._load()

    # ---- 持久化 ----

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        if isinstance(data.get("settings"), dict):
            self._settings = clamp_settings(data["settings"])
        if isinstance(data.get("lastRun"), dict):
            self._last_run = data["lastRun"]

    def _persist(self):
        payload = {"settings": self._settings, "lastRun": self._last_run}
        atomic_write(self.path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    # ---- 设置 ----

    def settings(self):
        with self._lock:
            return dict(self._settings)

    def save_settings(self, raw):
        with self._lock:
            self._settings = clamp_settings(raw)
            self._persist()
            return dict(self._settings)

    # ---- 运行状态 ----

    def running(self):
        with self._lock:
            return self._running

    def mark_running(self):
        """标记任务开始；已在运行时返回 False（防止手动/自动并发重复跑）。"""
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._progress = None
            return True

    def clear_running(self):
        with self._lock:
            self._running = False
            self._progress = None

    def set_progress(self, entries, total):
        with self._lock:
            self._progress = {"entries": entries, "total": total}

    def last_run(self):
        with self._lock:
            return dict(self._last_run) if self._last_run else None

    def finish_run(self, *, ok, error, trigger, days, cycle, report):
        from datetime import datetime, timezone

        with self._lock:
            self._last_run = {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "ok": bool(ok),
                "error": error,
                "trigger": trigger,
                "days": days,
                "cycle": cycle,
                "report": report,
            }
            self._persist()

    def status(self):
        with self._lock:
            return {
                "settings": dict(self._settings),
                "running": self._running,
                "progress": dict(self._progress) if self._progress else None,
                "lastRun": dict(self._last_run) if self._last_run else None,
            }
