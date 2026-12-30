"""申报数据持久化：declarations + published + settings + publishHistory。

文件 data/declare.json（挂载卷，不进 git），写入走 atomic_write + 备份轮转
（与账本 LedgerStore 一致）。published 里快照发布时的全部申报输入，
保证「这个结果是用哪些曲线算出来的」可追溯。

结构：
{
  "declarations": {"用户名": {"values": [21 个整数], "updatedAt": ISO}},
  "published": {"at": 本地ISO, "trigger": "auto"|"manual",
                "result": {...}, "inputs": {申报快照}} | null,
  "publishHistory": [{"at", "trigger", "geomean", "minSatisfaction", "count"}, ...],
  "settings": {"publishHourLocal": 0-23}
}
"""

import json
import shutil
import threading
from datetime import datetime
from pathlib import Path

from .store import atomic_write

__all__ = ["DeclareError", "DeclareStore", "DEFAULT_SETTINGS", "MAX_HISTORY"]

MAX_HISTORY = 90
DEFAULT_SETTINGS = {"publishHourLocal": 12}


class DeclareError(Exception):
    """申报数据文件问题。"""


class DeclareStore:
    def __init__(self, data_dir, keep_backups: int = 20):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "declare.json"
        self.backups_dir = self.data_dir / "backups"
        self.keep_backups = keep_backups
        self._lock = threading.Lock()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    # ---- 读 ----

    def load(self) -> dict:
        with self._lock:
            return self._load()

    def _load(self) -> dict:
        if not self.path.exists():
            return {
                "declarations": {},
                "published": None,
                "publishHistory": [],
                "settings": dict(DEFAULT_SETTINGS),
            }
        try:
            with open(self.path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
        except ValueError as exc:
            raise DeclareError(f"declare.json 不是有效的 JSON 文件：{exc}") from exc
        if not isinstance(data, dict):
            raise DeclareError("declare.json 必须是 JSON 对象。")
        if not isinstance(data.setdefault("declarations", {}), dict):
            raise DeclareError("declare.json 的 declarations 必须是对象。")
        if not isinstance(data.setdefault("publishHistory", []), list):
            raise DeclareError("declare.json 的 publishHistory 必须是列表。")
        data.setdefault("published", None)
        settings = data.setdefault("settings", {})
        if not isinstance(settings, dict):
            raise DeclareError("declare.json 的 settings 必须是对象。")
        try:
            settings["publishHourLocal"] = int(settings.get("publishHourLocal", 12))
        except (TypeError, ValueError) as exc:
            raise DeclareError("declare.json 的发布时刻设置不合法。") from exc
        return data

    # ---- 写 ----

    def update(self, mutate) -> None:
        """加锁读-改-写；mutate 直接修改 data，无返回值。"""
        with self._lock:
            data = self._load()
            mutate(data)
            self._save(data)

    def _save(self, data: dict) -> None:
        if self.path.exists():
            self._backup()
        atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def _backup(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = self.backups_dir / f"declare-{stamp}.json"
        shutil.copy2(self.path, target)
        backups = sorted(
            (item for item in self.backups_dir.glob("declare-*.json") if item.is_file()),
            key=lambda item: item.name,
        )
        stale = backups if self.keep_backups <= 0 else backups[: -self.keep_backups]
        for item in stale:
            item.unlink(missing_ok=True)

    # ---- 具体操作 ----

    def set_declaration(self, username: str, values: list, updated_at: str, member_id=None) -> None:
        def mutate(data):
            data["declarations"][username] = {
                "values": values,
                "updatedAt": updated_at,
                "memberId": member_id,  # 元数据：用于结果展示时对齐账本成员配色
            }

        self.update(mutate)

    def publish(self, result: dict, inputs: dict, published_at: str, trigger: str) -> None:
        def mutate(data):
            data["published"] = {
                "at": published_at,
                "trigger": trigger,
                "result": result,
                "inputs": inputs,
            }
            data["publishHistory"] = [{
                "at": published_at,
                "trigger": trigger,
                "geomean": result["geomean"],
                "minSatisfaction": result["minSatisfaction"],
                "count": len(result["participants"]),
            }, *data["publishHistory"]][:MAX_HISTORY]

        self.update(mutate)

    def set_publish_hour(self, hour: int) -> None:
        def mutate(data):
            data["settings"]["publishHourLocal"] = int(hour)

        self.update(mutate)
