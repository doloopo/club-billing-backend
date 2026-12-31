"""API 集成测试：鉴权、保存流程、看板密码门、静态页。"""

from server.ledger import validate_ledger

from conftest import ADMIN_PASSWORD, SAMPLE_LEDGER, VIEWER_PASSWORD, login


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ledger_public_and_empty(client):
    response = client.get("/api/ledger")
    assert response.status_code == 200
    assert response.json() == {"members": [], "periods": []}
    assert response.headers["cache-control"] == "no-store"


def test_admin_endpoints_require_login(client):
    assert client.get("/api/admin/ledger").status_code == 401
    put = client.put("/api/admin/ledger", json={"revision": 0, "ledger": SAMPLE_LEDGER})
    assert put.status_code == 401


def test_login_wrong_password(client):
    response = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert response.status_code == 401
    assert response.json()["error"] == "用户名或密码不正确。"


def test_login_unknown_user_same_error(client):
    # 未知用户与错误密码返回同样口径的错误，不泄露账户存在性。
    response = client.post("/api/auth/login", json={"username": "nobody", "password": "wrong"})
    assert response.status_code == 401
    assert response.json()["error"] == "用户名或密码不正确。"


def test_login_rate_limit(client):
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    response = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert response.status_code == 429


def test_login_logout_flow(client):
    login(client)
    assert client.get("/api/admin/ledger").status_code == 200

    client.post("/api/auth/logout")
    assert client.get("/api/admin/ledger").status_code == 401


def test_save_and_publish_roundtrip(client):
    login(client)

    loaded = client.get("/api/admin/ledger")
    assert loaded.status_code == 200
    revision = loaded.json()["revision"]
    assert revision == 0

    saved = client.put("/api/admin/ledger", json={"revision": revision, "ledger": SAMPLE_LEDGER})
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 1

    published = client.get("/api/ledger")
    assert published.status_code == 200
    assert validate_ledger(published.json()) == validate_ledger(SAMPLE_LEDGER)

    admin_view = client.get("/api/admin/ledger").json()
    assert admin_view["revision"] == 1


def test_stale_revision_conflict(client):
    login(client)
    first = client.put("/api/admin/ledger", json={"revision": 0, "ledger": SAMPLE_LEDGER})
    assert first.status_code == 200

    second = client.put("/api/admin/ledger", json={"revision": 0, "ledger": SAMPLE_LEDGER})
    assert second.status_code == 409
    assert second.json()["currentRevision"] == 1

    # 服务器上的账本没有被旧版本覆盖。
    assert client.get("/api/admin/ledger").json()["revision"] == 1


def test_server_side_validation_rejects_bad_ledger(client):
    login(client)
    bad = {"members": [{"id": "m", "name": "甲"}, {"id": "m", "name": "乙"}], "periods": []}
    response = client.put("/api/admin/ledger", json={"revision": 0, "ledger": bad})
    assert response.status_code == 400
    assert "重复" in response.json()["error"]


def test_malformed_body_rejected(client):
    login(client)
    response = client.put("/api/admin/ledger", json={"revision": -1, "ledger": {}})
    assert response.status_code == 422


def test_viewer_password_gate(protected_client):
    locked = protected_client.get("/api/ledger")
    assert locked.status_code == 401
    assert locked.json()["error"] == "viewer_password_required"

    wrong = protected_client.post("/api/viewer/unlock", json={"password": "nope"})
    assert wrong.status_code == 401
    assert protected_client.get("/api/ledger").status_code == 401

    ok = protected_client.post("/api/viewer/unlock", json={"password": VIEWER_PASSWORD})
    assert ok.status_code == 200
    assert protected_client.get("/api/ledger").status_code == 200


def test_viewer_unlock_rate_limited(protected_client):
    for _ in range(5):
        protected_client.post("/api/viewer/unlock", json={"password": "nope"})
    response = protected_client.post("/api/viewer/unlock", json={"password": VIEWER_PASSWORD})
    assert response.status_code == 429


def test_static_pages(client):
    index = client.get("/")
    assert index.status_code == 200
    assert "账单看板" in index.text

    admin = client.get("/admin")
    assert admin.status_code == 200
    assert "管理员录入" in admin.text

    assert client.get("/declare").status_code == 200
    assert client.get("/declare-admin").status_code == 200

    assert client.get("/billing.js").status_code == 200
    assert client.get("/admin.js").status_code == 200


def test_shared_styles_cached_and_compressed(client):
    response = client.get("/app.css", headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert "--green" in response.text
    assert "max-age=604800" in response.headers["cache-control"]
    assert response.headers["content-encoding"] == "gzip"
