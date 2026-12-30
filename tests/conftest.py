import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 用量同步的周期边界按「本地挂钟时间」与 CSV 绝对时间比较（与原脚本/浏览器一致），
# 测试必须固定在东八区，否则边界归档结果随时区漂移。
os.environ["TZ"] = "Asia/Shanghai"
if hasattr(time, "tzset"):
    time.tzset()

# create_app() 在模块导入时也会用环境变量构建一个全局 app，
# 这里给测试进程一个兜底环境，避免导入报错。
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("ADMIN_PASSWORD", "test-admin-password")
os.environ.setdefault("BILLING_DATA_DIR", str(REPO_ROOT / "data"))

import pytest
from fastapi.testclient import TestClient

from server.main import create_app

SAMPLE_LEDGER = {
    "members": [
        {"id": "member-1", "name": "甲"},
        {"id": "member-2", "name": "乙"},
    ],
    "periods": [
        {
            "id": "period-1",
            "start": "2026-01-01",
            "end": "2026-03-31",
            "expenses": [
                {"date": "2026-01-05", "description": "购买网球", "amount": "100"},
            ],
            "cycles": [
                {
                    "start": "2026-01-01",
                    "end": "2026-01-07T23:59:59",
                    "allocations": [
                        {"memberId": "member-1", "points": "60"},
                        {"memberId": "member-2", "points": "40", "actualPoints": "35.5"},
                    ],
                },
            ],
        }
    ],
}

ADMIN_PASSWORD = "admin-pw"
VIEWER_PASSWORD = "viewer-pw"


def make_client(tmp_path, **overrides):
    options = {
        "data_dir": tmp_path / "data",
        "static_dir": REPO_ROOT / "billing",
        "secret_key": "test-secret",
        "admin_password": ADMIN_PASSWORD,
        "viewer_password": None,
        "cookie_secure": False,
    }
    options.update(overrides)
    return TestClient(create_app(**options))


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)


@pytest.fixture
def protected_client(tmp_path):
    return make_client(tmp_path, viewer_password=VIEWER_PASSWORD)


def login(client, username="admin", password=ADMIN_PASSWORD):
    """统一账户登录；成功后断言 200。"""
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def create_member(client, username, password, member_id, member_name="成员"):
    """管理员登录后创建一个成员账户（含账本成员，供 memberId 引用）。"""
    login(client)
    ledger = client.get("/api/admin/ledger")
    revision = ledger.json()["revision"]
    saved = client.put("/api/admin/ledger", json={"revision": revision, "ledger": {
        "members": [{"id": "member-1", "name": "甲"}, {"id": "member-2", "name": "乙"}],
        "periods": [],
    }})
    assert saved.status_code == 200, saved.text
    created = client.post("/api/admin/users", json={
        "username": username, "password": password, "role": "member", "memberId": member_id,
    })
    assert created.status_code == 200, created.text
    client.post("/api/auth/logout")
