"""用量同步 API 集成测试：fetch_events 打桩，验证全管线落账与并发/冲突行为。"""

import time

from server.store import StaleRevision

from conftest import ADMIN_PASSWORD, SAMPLE_LEDGER, login, make_client


def make_entry(at, label, total):
    return {
        "at": at,
        "label": label,
        "cost": {"total": total, "billed_output_tokens": 10,
                 "uncached_input_tokens": 1, "cache_read_tokens": 0, "cache_write_tokens": 0},
        "execution": {"latency_ms": 100},
        "accounting_quality": "complete",
    }


ENTRIES = [
    make_entry("2026-01-02T03:00:00.000Z", "甲", 1.5),
    make_entry("2026-01-03T10:00:00.000Z", "乙", 2.25),
]


def wait_sync_done(client, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get("/api/admin/sync").json()
        if not data.get("running"):
            return data
        time.sleep(0.02)
    raise AssertionError("同步任务未在期限内完成")


def sync_client(tmp_path, fetch_events):
    return make_client(
        tmp_path,
        cpa_management_key="test-cpa-key",
        fetch_events=fetch_events,
        with_scheduler=False,
    )


def test_disabled_without_management_key(tmp_path):
    client = make_client(tmp_path)  # 未配置 CPA_MANAGEMENT_KEY
    login(client)
    assert client.get("/api/admin/sync").status_code == 503

    response = client.post("/api/admin/sync", json={"days": 10, "noNewCycle": True})
    assert response.status_code == 503
    assert "CPA_MANAGEMENT_KEY" in response.json()["message"]

    put = client.put("/api/admin/sync/settings",
                     json={"autoEnabled": True, "intervalMinutes": 30, "days": 10, "noNewCycle": False})
    assert put.status_code == 503


def test_sync_endpoints_require_login(tmp_path):
    client = sync_client(tmp_path, lambda days, on_progress=None: ENTRIES)
    assert client.get("/api/admin/sync").status_code == 401
    assert client.post("/api/admin/sync", json={"days": 10, "noNewCycle": True}).status_code == 401
    assert client.put("/api/admin/sync/settings",
                      json={"autoEnabled": False, "intervalMinutes": 30, "days": 10,
                            "noNewCycle": False}).status_code == 401


def test_manual_sync_end_to_end(tmp_path):
    client = sync_client(tmp_path, lambda days, on_progress=None: ENTRIES)
    login(client)
    assert client.put("/api/admin/ledger", json={"revision": 0, "ledger": SAMPLE_LEDGER}).status_code == 200

    started = client.post("/api/admin/sync", json={"days": 10, "noNewCycle": True})
    assert started.status_code == 200
    assert started.json()["started"] is True

    status = wait_sync_done(client)
    last = status["lastRun"]
    assert last["ok"] is True, last["error"]
    assert last["trigger"] == "manual"
    assert last["report"]["applied"][0]["sum"] == "1.5"
    assert last["report"]["targetCycle"]["index"] == 1

    # 账本已被更新（乙的原值 35.5 被覆盖为 2.25）
    published = client.get("/api/ledger").json()
    allocations = published["periods"][0]["cycles"][0]["allocations"]
    actuals = {row["memberId"]: row["actualPoints"] for row in allocations}
    assert actuals == {"member-1": "1.5", "member-2": "2.25"}

    # 看板响应附带同步时间
    assert published["lastSyncAt"]
    assert published["lastSyncOk"] is True

    # 同步推进了 revision
    assert client.get("/api/admin/ledger").json()["revision"] == 2


def test_sync_reports_upstream_failure(tmp_path):
    def failing(days, on_progress=None):
        from server.cpa import CpaError
        raise CpaError("认证失败(401)，请检查 CPA_MANAGEMENT_KEY 是否正确。")

    client = sync_client(tmp_path, failing)
    login(client)
    client.post("/api/admin/sync", json={"days": 3, "noNewCycle": True})
    status = wait_sync_done(client)
    assert status["lastRun"]["ok"] is False
    assert "401" in status["lastRun"]["error"]
    # 失败不动账本
    assert client.get("/api/admin/ledger").json()["revision"] == 0


def test_double_run_rejected(tmp_path):
    def slow_fetch(days, on_progress=None):
        time.sleep(0.6)
        return ENTRIES

    client = sync_client(tmp_path, slow_fetch)
    login(client)
    first = client.post("/api/admin/sync", json={"days": 10, "noNewCycle": True})
    assert first.status_code == 200
    second = client.post("/api/admin/sync", json={"days": 10, "noNewCycle": True})
    assert second.status_code == 409
    assert second.json()["error"] == "sync_running"
    wait_sync_done(client)


def test_settings_crud_and_clamping(tmp_path):
    client = sync_client(tmp_path, lambda days, on_progress=None: [])
    login(client)

    response = client.put("/api/admin/sync/settings", json={
        "autoEnabled": True, "intervalMinutes": 1, "days": 99, "noNewCycle": True,
    })
    assert response.status_code == 200
    settings = response.json()["settings"]
    assert settings["intervalMinutes"] == 5    # 最小 5 分钟
    assert settings["days"] == 31              # 上限 31
    assert settings["autoEnabled"] is True

    # 持久化：新应用实例（同 data 目录）读回相同设置
    from server.main import create_app
    other = make_client(tmp_path, cpa_management_key="k", with_scheduler=False)
    login(other)
    assert other.get("/api/admin/sync").json()["settings"] == settings


def test_stale_revision_retries_then_succeeds(tmp_path):
    client = sync_client(tmp_path, lambda days, on_progress=None: ENTRIES)
    login(client)
    assert client.put("/api/admin/ledger", json={"revision": 0, "ledger": SAMPLE_LEDGER}).status_code == 200

    app = client.app
    real_save = app.state.store.save
    attempts = {"count": 0}

    def flaky_save(ledger, expected_revision):
        # 第一次保存模拟「管理员刚好保存过」，触发任务内的重试路径
        if attempts["count"] == 0:
            attempts["count"] += 1
            raise StaleRevision(99)
        return real_save(ledger, expected_revision)

    app.state.store.save = flaky_save
    try:
        client.post("/api/admin/sync", json={"days": 10, "noNewCycle": True})
        status = wait_sync_done(client)
        assert status["lastRun"]["ok"] is True, status["lastRun"]["error"]
        assert attempts["count"] == 1
    finally:
        app.state.store.save = real_save


def test_empty_fetch_is_a_clean_noop(tmp_path):
    client = sync_client(tmp_path, lambda days, on_progress=None: [])
    login(client)
    client.put("/api/admin/ledger", json={"revision": 0, "ledger": SAMPLE_LEDGER})
    client.post("/api/admin/sync", json={"days": 10, "noNewCycle": True})
    status = wait_sync_done(client)
    assert status["lastRun"]["ok"] is True
    assert status["lastRun"]["report"]["note"] == "该时间范围内没有事件。"
    assert client.get("/api/admin/ledger").json()["revision"] == 1  # 账本未变
