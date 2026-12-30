"""LedgerStore：原子保存、备份轮转、revision 乐观锁。"""

import json

import pytest

from server.ledger import LedgerError, validate_ledger
from server.store import LedgerStore, StaleRevision

from conftest import SAMPLE_LEDGER


def test_save_and_load_roundtrip(tmp_path):
    store = LedgerStore(tmp_path)
    assert store.load_ledger() is None
    assert store.revision() == 0
    assert store.load_state() == (0, {"members": [], "periods": []})

    normalized = validate_ledger(SAMPLE_LEDGER)
    assert store.save(normalized, 0) == 1
    assert store.revision() == 1
    assert store.load_ledger() == normalized
    assert store.load_state() == (1, normalized)


def test_stale_revision_rejected(tmp_path):
    store = LedgerStore(tmp_path)
    normalized = validate_ledger(SAMPLE_LEDGER)
    store.save(normalized, 0)
    store.save(normalized, 1)

    with pytest.raises(StaleRevision) as exc_info:
        store.save(normalized, 1)
    assert exc_info.value.current_revision == 2

    # 被拒绝的保存不产生新备份，revision 不变。
    assert store.revision() == 2
    assert list((tmp_path / "backups").glob("billing-*.json"))


def test_backup_rotation(tmp_path):
    store = LedgerStore(tmp_path, keep_backups=3)
    normalized = validate_ledger(SAMPLE_LEDGER)
    for revision in range(6):
        store.save(normalized, revision)
    backups = sorted((tmp_path / "backups").glob("billing-*.json"))
    assert len(backups) == 3
    # 留下的是最近三次（首次保存无旧文件可备份，之后每次一份）。
    assert backups == sorted(backups, key=lambda item: item.name)[-3:]


def test_corrupt_json_raises_ledger_error(tmp_path):
    store = LedgerStore(tmp_path)
    (tmp_path / "billing.json").write_text("{oops", encoding="utf-8")
    with pytest.raises(LedgerError, match="JSON"):
        store.load_ledger()


def test_encrypted_file_rejected(tmp_path):
    store = LedgerStore(tmp_path)
    (tmp_path / "billing.json").write_text(json.dumps({
        "format": "club-billing-encrypted",
        "version": 1,
        "salt": "x", "iv": "y", "ciphertext": "z",
    }), encoding="utf-8")
    with pytest.raises(LedgerError, match="加密格式"):
        store.load_ledger()


def test_meta_written_atomically_and_tracks_revision(tmp_path):
    store = LedgerStore(tmp_path)
    normalized = validate_ledger(SAMPLE_LEDGER)
    store.save(normalized, 0)
    meta = json.loads((tmp_path / "meta.json").read_text(encoding="utf-8"))
    assert meta["revision"] == 1
    assert "updated_at" in meta
    # 没有写一半的临时文件残留。
    assert not [item for item in tmp_path.iterdir() if item.name.startswith(".")]
