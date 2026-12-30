"""申报功能 API 集成测试：登录、申报提交、优化发布、权限矩阵、定时发布。"""

import pytest

from conftest import ADMIN_PASSWORD, create_member, login, make_client

MEMBER_PASSWORD = "member-pass-1"
GOOD_CC = [90] * 20 + [100]
GOOD_JRY = [1, 2, 3, 4, 5, 8, 12, 18, 26, 36, 48, 60, 70, 78, 84, 88, 92, 95, 97, 99, 100]


@pytest.fixture
def members(tmp_path):
    """已创建 cc / jry 两个成员账户的 client（管理员会话保持登录）。"""
    client = make_client(tmp_path)
    create_member(client, "cc", MEMBER_PASSWORD, "member-1")
    create_member(client, "jry", MEMBER_PASSWORD, "member-2")
    login(client)
    return client


def member_session(tmp_path, username):
    client = make_client(tmp_path)
    login(client, username=username, password=MEMBER_PASSWORD)
    return client


def declare(client, values):
    return client.put("/api/declare/me", json={"values": values})


# ---- 申报提交 ----

def test_declare_requires_login(client):
    assert client.get("/api/declare/me").status_code == 401
    assert declare(client, GOOD_CC).status_code == 401


def test_declare_requires_member_binding(members):
    admins = make_client(members.app.state.store.data_dir.parent)
    login(admins)
    response = declare(admins, GOOD_CC)
    assert response.status_code == 403
    assert response.json()["error"] == "no_member_binding"


def test_declare_submit_and_reload(members, tmp_path):
    cc = member_session(tmp_path, "cc")
    response = declare(cc, GOOD_CC)
    assert response.status_code == 200, response.text
    assert response.json()["declaration"]["values"] == GOOD_CC

    again = member_session(tmp_path, "cc")
    me = again.get("/api/declare/me").json()
    assert me["declaration"]["values"] == GOOD_CC
    assert me["username"] == "cc"
    assert me["memberId"] == "member-1"
    assert me["published"] is None


def test_declare_rejects_bad_values(members, tmp_path):
    cc = member_session(tmp_path, "cc")
    for values in (GOOD_CC[:20], [0] + GOOD_CC[1:], [101] + GOOD_CC[1:], ["x"] + GOOD_CC[1:]):
        response = declare(cc, values)
        assert response.status_code == 400, values
    # 服务器上的数据未被污染
    fresh = member_session(tmp_path, "cc")
    assert fresh.get("/api/declare/me").json()["declaration"] is None


def test_declare_overwrites_previous(members, tmp_path):
    cc = member_session(tmp_path, "cc")
    assert declare(cc, GOOD_CC).status_code == 200
    changed = [80] * 20 + [100]
    assert declare(cc, changed).status_code == 200
    assert cc.get("/api/declare/me").json()["declaration"]["values"] == changed


def test_declare_rejects_without_full_satisfaction(members, tmp_path):
    cc = member_session(tmp_path, "cc")
    response = declare(cc, [50] * 21)
    assert response.status_code == 400
    assert "100%" in response.json()["error"]


# ---- 优化与发布 ----

def test_admin_overview_and_draft(members, tmp_path):
    declare(member_session(tmp_path, "cc"), GOOD_CC)
    declare(member_session(tmp_path, "jry"), GOOD_JRY)

    overview = members.get("/api/admin/declare/overview").json()
    # 全部账户（含管理员）都返回，管理员账户从此可在面板中管理
    assert {user["username"] for user in overview["users"]} == {"admin", "cc", "jry"}
    assert [user["username"] for user in overview["users"] if user["role"] == "member"] == ["cc", "jry"]
    assert overview["settings"]["publishHourLocal"] == 12
    # 申报记录带上 memberId（展示配色用的元数据）
    assert overview["declarations"]["cc"]["memberId"] == "member-1"
    draft = overview["draft"]
    assert draft["participants"] == ["cc", "jry"]
    assert sum(draft["q"].values()) == 100
    assert 0 < draft["geomean"] <= 1
    assert draft["minSatisfaction"] == min(draft["satisfaction"].values())
    # 甲（cc）很快满足，乙（jry）需要更多 → 乙分得更多
    assert draft["q"]["jry"] > draft["q"]["cc"]
    # 管理员看得到 inputs 快照
    assert overview["published"] is None


def test_publish_flow_and_member_visibility(members, tmp_path):
    cc = member_session(tmp_path, "cc")
    declare(cc, GOOD_CC)
    jry = member_session(tmp_path, "jry")
    declare(jry, GOOD_JRY)

    published = members.post("/api/admin/declare/publish")
    assert published.status_code == 200, published.text
    data = published.json()["published"]
    assert data["trigger"] == "manual"
    assert data["result"]["participants"] == ["cc", "jry"]
    assert data["result"]["memberIds"] == {"cc": "member-1", "jry": "member-2"}
    assert "inputs" in data

    # 成员看到公布结果，但看不到 inputs（他人原始申报）
    me = cc.get("/api/declare/me").json()
    assert me["published"]["result"]["participants"] == ["cc", "jry"]
    assert "inputs" not in me["published"]
    assert me["published"]["result"]["q"]["cc"] == data["result"]["q"]["cc"]

    # 历史滚动
    overview = members.get("/api/admin/declare/overview").json()
    assert overview["history"][0]["trigger"] == "manual"
    assert overview["history"][0]["count"] == 2


def test_publish_without_declarations(client):
    login(client)
    response = client.post("/api/admin/declare/publish")
    assert response.status_code == 400
    assert response.json()["error"] == "no_declarations"


def test_admin_sees_draft_error_for_corrupt_data(members, tmp_path):
    declare(member_session(tmp_path, "cc"), GOOD_CC)
    store = members.app.state.declare_store

    def corrupt(data):
        data["declarations"]["cc"] = {"values": [5, 5], "updatedAt": "x"}

    store.update(corrupt)
    overview = members.get("/api/admin/declare/overview").json()
    assert "error" in overview["draft"]


# ---- 定时发布 ----

def test_auto_publish_after_publish_hour(members, tmp_path):
    import datetime

    declare(member_session(tmp_path, "cc"), GOOD_CC)
    declare(member_session(tmp_path, "jry"), GOOD_JRY)

    base = datetime.datetime.now().astimezone()

    class FakeNow:
        """真实日期 + 受控时钟：发布时间戳用的是真实 now，日期必须对得上。"""

        def __init__(self, hour, day_offset=0):
            self.value = (base + datetime.timedelta(days=day_offset)).replace(
                hour=hour, minute=0, second=0, microsecond=0)

        def astimezone(self):
            return self.value

        def strftime(self, fmt):
            return self.value.strftime(fmt)

    app = members.app.state
    # 11 点（默认 12 点发布）：未到点，不发布
    app.maybe_auto_publish(now=FakeNow(11))
    assert members.get("/api/admin/declare/overview").json()["published"] is None
    # 12 点：发布
    app.maybe_auto_publish(now=FakeNow(12))
    published = members.get("/api/admin/declare/overview").json()["published"]
    assert published is not None
    assert published["trigger"] == "auto"
    # 同一天再次到点：不重复发布
    app.maybe_auto_publish(now=FakeNow(13))
    assert members.get("/api/admin/declare/overview").json()["published"]["at"] == published["at"]
    # 次日到点：再次发布
    app.maybe_auto_publish(now=FakeNow(12, day_offset=1))
    history = members.get("/api/admin/declare/overview").json()["history"]
    assert len(history) == 2
    assert history[0]["trigger"] == "auto"


def test_auto_publish_skipped_when_no_declarations(client):
    login(client)
    client.app.state.maybe_auto_publish()  # 不应抛异常，也不应产生 published
    assert client.get("/api/admin/declare/overview").json()["published"] is None


def test_auto_publish_invalidates_on_new_day_only(members, tmp_path):
    # 无申报时先把发布时刻设为 0 点（任何时刻都算到点），之后补申报 → 立即补发
    assert members.put("/api/admin/declare/settings", json={"publishHourLocal": 0}).status_code == 200
    declare(member_session(tmp_path, "cc"), GOOD_CC)
    members.app.state.maybe_auto_publish()
    published = members.get("/api/admin/declare/overview").json()["published"]
    assert published is not None and published["trigger"] == "auto"


# ---- 权限矩阵 ----

def test_member_cannot_access_admin_apis(tmp_path):
    create_member(make_client(tmp_path), "cc", MEMBER_PASSWORD, "member-1")
    cc = member_session(tmp_path, "cc")
    assert cc.get("/api/admin/declare/overview").status_code == 401
    assert cc.post("/api/admin/declare/publish").status_code == 401
    assert cc.put("/api/admin/declare/settings", json={"publishHourLocal": 1}).status_code == 401
    assert cc.get("/api/admin/users").status_code == 401
    assert cc.post("/api/admin/users", json={
        "username": "x", "password": "long-enough", "role": "member", "memberId": "member-1",
    }).status_code == 401


def test_admin_login_required_for_declare_admin(tmp_path):
    client = make_client(tmp_path)
    assert client.get("/api/admin/declare/overview").status_code == 401


# ---- 账户管理 API ----

def test_user_management_flow(tmp_path):
    client = make_client(tmp_path)
    login(client)

    created = client.post("/api/admin/users", json={
        "username": "cc", "password": MEMBER_PASSWORD, "role": "member", "memberId": "member-1"})
    assert created.status_code == 200

    # 管理员账户同样可以创建，并在账户列表中出现（回归：此前 overview 只回成员账户）
    admin_created = client.post("/api/admin/users", json={
        "username": "root2", "password": MEMBER_PASSWORD, "role": "admin"})
    assert admin_created.status_code == 200
    overview = client.get("/api/admin/declare/overview").json()
    assert {user["username"] for user in overview["users"]} >= {"cc", "root2", "admin"}

    duplicate = client.post("/api/admin/users", json={
        "username": "CC", "password": MEMBER_PASSWORD, "role": "member", "memberId": "member-1"})
    assert duplicate.status_code == 400

    missing_member = client.post("/api/admin/users", json={
        "username": "dd", "password": MEMBER_PASSWORD, "role": "member"})
    assert missing_member.status_code == 400

    listed = [user for user in client.get("/api/admin/users").json()["users"]
              if user["role"] == "member"]
    assert [user["username"] for user in listed] == ["cc"]
    assert all("passwordHash" not in user for user in listed)

    # 重置密码后旧会话失效
    cc = member_session(tmp_path, "cc")
    assert cc.get("/api/declare/me").status_code == 200
    reset = client.post("/api/admin/users/cc/password", json={"password": "brand-new-pass"})
    assert reset.status_code == 200
    assert cc.get("/api/declare/me").status_code == 401

    # 禁用后无法登录；旧会话失效
    disabled = client.post("/api/admin/users/cc/enabled", json={"enabled": False})
    assert disabled.status_code == 200
    fresh = make_client(tmp_path)
    response = fresh.post("/api/auth/login", json={"username": "cc", "password": "brand-new-pass"})
    assert response.status_code == 401

    # 不能删自己
    self_delete = client.delete("/api/admin/users/admin")
    assert self_delete.status_code == 400

    # 删除后登录失败
    assert client.delete("/api/admin/users/cc").status_code == 200
    assert fresh.post("/api/auth/login", json={
        "username": "cc", "password": "brand-new-pass"}).status_code == 401


def test_login_rate_limit_per_username(tmp_path):
    create_member(make_client(tmp_path), "cc", MEMBER_PASSWORD, "member-1")
    client = make_client(tmp_path)
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "cc", "password": "wrong"})
    assert client.post("/api/auth/login", json={
        "username": "cc", "password": MEMBER_PASSWORD}).status_code == 429
    # 别的用户名不受影响
    assert client.post("/api/auth/login", json={
        "username": "admin", "password": ADMIN_PASSWORD}).status_code == 200


def test_bootstrap_from_env_then_reuse(tmp_path):
    # 首次启动：ADMIN_PASSWORD 引导 admin；再次启动：账户文件已存在，环境变量改了也无所谓
    first = make_client(tmp_path, admin_password="first-pass-1")
    login(first, password="first-pass-1")
    assert first.post("/api/auth/logout").status_code == 200

    second = make_client(tmp_path, admin_password="changed-pass-2")
    response = second.post("/api/auth/login", json={"username": "admin", "password": "changed-pass-2"})
    assert response.status_code == 401
    login(second, password="first-pass-1")
