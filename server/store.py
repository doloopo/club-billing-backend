"""账本持久化：原子写入、备份轮转、revision 乐观锁。

数据文件格式与静态时代的 billing.json 完全一致（明文 JSON），迁移零成本；
revision 单独记在 meta.json 里，不污染账本文件本身。
"""

import json
import os
import shutil
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from .ledger import ENCRYPTED_FORMAT, LedgerError

__all__ = ["LedgerStore", "StaleRevision"]

EMPTY_LEDGER = {"members": [], "periods": []}


class StaleRevision(Exception):
    """提交的 revision 与服务器当前版本不一致（账本已被别处修改）。"""

    def __init__(self, current_revision: int):
        super().__init__(f"服务器账本已是版本 {current_revision}，与提交的版本不一致。")
        self.current_revision = current_revision


def _atomic_write(path: Path, text: str) -> None:
    """先写同目录临时文件并 fsync，再 os.replace 原子替换，避免写一半损坏。"""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.tmp-")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class LedgerStore:
    def __init__(self, data_dir, keep_backups: int = 20):
        self.data_dir = Path(data_dir)
        self.ledger_path = self.data_dir / "billing.json"
        self.meta_path = self.data_dir / "meta.json"
        self.backups_dir = self.data_dir / "backups"
        self.keep_backups = keep_backups
        self._lock = threading.Lock()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    def load_ledger(self):
        """读取账本；尚无文件时返回 None。文件损坏/为加密格式时抛 LedgerError。"""
        with self._lock:
            if not self.ledger_path.exists():
                return None
            try:
                with open(self.ledger_path, "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)
            except ValueError as exc:
                raise LedgerError(f"billing.json 不是有效的 JSON 文件：{exc}") from exc
        if isinstance(data, dict) and data.get("format") == ENCRYPTED_FORMAT:
            raise LedgerError(
                "服务器上的账本是加密格式（club-billing-encrypted）。"
                "请在管理员页面导入该文件并保存一次，转换为明文账本。"
            )
        return data

    def revision(self) -> int:
        with self._lock:
            return self._read_revision()

    def _read_revision(self) -> int:
        try:
            with open(self.meta_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return int(data["revision"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def load_state(self):
        """返回 (revision, ledger)；尚无账本时返回 (0, 空账本)。"""
        ledger = self.load_ledger()
        if ledger is None:
            ledger = EMPTY_LEDGER
        return self._read_revision(), ledger

    def save(self, ledger, expected_revision: int) -> int:
        """保存（已校验规范化的）账本，返回新 revision。

        revision 不匹配时抛 StaleRevision，写入不会发生。
        """
        with self._lock:
            current = self._read_revision()
            if current != expected_revision:
                raise StaleRevision(current)
            new_revision = current + 1
            if self.ledger_path.exists():
                self._backup()
            _atomic_write(self.ledger_path, json.dumps(ledger, ensure_ascii=False, indent=2) + "\n")
            updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _atomic_write(
                self.meta_path,
                json.dumps({"revision": new_revision, "updated_at": updated_at}, ensure_ascii=False, indent=2) + "\n",
            )
            return new_revision

    def _backup(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = self.backups_dir / f"billing-{stamp}.json"
        shutil.copy2(self.ledger_path, target)
        backups = sorted(
            (item for item in self.backups_dir.glob("billing-*.json") if item.is_file()),
            key=lambda item: item.name,
        )
        # keep_backups <= 0 表示不保留备份（不推荐）；否则只留最近 N 份。
        stale = backups if self.keep_backups <= 0 else backups[: -self.keep_backups]
        for item in stale:
            item.unlink(missing_ok=True)
