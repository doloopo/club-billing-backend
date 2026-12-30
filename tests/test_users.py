"""UserStore 单元测试：引导、哈希、CRUD、authVersion 会话失效。"""

import json

import pytest

from server.users import MIN_PASSWORD_LENGTH, UserError, UserStore, hash_password, verify_password

PASSWORD = "member-password-1"


def make_store(tmp_path):
    return UserStore(tmp_path)


def test_bootstrap_creates_admin(tmp_path):
    store = make_store(tmp_path)
    assert not store.exists()
    store.bootstrap(PASSWORD)
    assert store.exists()
    users = store.load()
    assert len(users) == 1
    assert users[0]["username"] == "admin"
    assert users[0]["role"] == "admin"
    assert "passwordHash" in users[0]
    assert users[0]["passwordHash"].startswith("pbkdf2_sha256$")


def test_bootstrap_refuses_when_exists_or_empty(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    with pytest.raises(UserError):
        store.bootstrap("again")
    with pytest.raises(UserError):
        make_store(tmp_path / "other").bootstrap("")


def test_password_hash_and_verify(tmp_path):
    encoded = hash_password("密码口令123")
    assert encoded != hash_password("密码口令123")  # 盐不同 → 哈希不同
    assert verify_password("密码口令123", encoded)
    assert not verify_password("密码口令124", encoded)
    assert not verify_password("密码口令123", "garbage")
    assert not verify_password("密码口令123", "md5$1$aa$bb")
    assert not verify_password("密码口令123", "pbkdf2_sha256$99999999999$aa$bb")
    assert len(encoded.split("$")) == 4


def test_verify_login(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    assert store.verify_login("admin", PASSWORD) is not None
    assert store.verify_login("ADMIN", PASSWORD) is not None  # 大小写不敏感
    assert store.verify_login("admin", "wrong") is None
    assert store.verify_login("nobody", PASSWORD) is None
    assert store.verify_login("admin", "") is None


def test_create_user_validation(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    store.create_user("cc", "long-enough", "member", "member-1")
    with pytest.raises(UserError, match="已存在"):
        store.create_user("CC", "long-enough", "member", "member-1")
    with pytest.raises(UserError, match="绑定"):
        store.create_user("dd", "long-enough", "member", None)
    with pytest.raises(UserError, match="用户名"):
        store.create_user("空 格", "long-enough", "member", "member-1")
    with pytest.raises(UserError, match=f"{MIN_PASSWORD_LENGTH}"):
        store.create_user("dd", "short", "member", "member-1")
    with pytest.raises(UserError, match="角色"):
        store.create_user("dd", "long-enough", "root", None)


def test_set_password_invalidates_sessions(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    store.create_user("cc", "long-enough", "member", "member-1")
    user = store._find(store.load(), "cc")
    version = user["authVersion"]
    store.set_password("cc", "even-longer-password")
    assert store._find(store.load(), "cc")["authVersion"] == version + 1
    assert store.check_session("cc", version) is None
    assert store.verify_login("cc", "long-enough") is None
    assert store.verify_login("cc", "even-longer-password") is not None
    with pytest.raises(UserError):
        store.set_password("cc", "short")


def test_disable_and_enable(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    store.create_user("cc", "long-enough", "member", "member-1")
    store.set_enabled("cc", False)
    assert store.verify_login("cc", "long-enough") is None
    assert store.check_session("cc", 1) is None
    store.set_enabled("cc", True)
    assert store.verify_login("cc", "long-enough") is not None


def test_remove_user_guards(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    store.create_user("cc", "long-enough", "member", "member-1")
    with pytest.raises(UserError, match="自己"):
        store.remove_user("admin", "admin")
    store.remove_user("cc", "admin")
    with pytest.raises(UserError, match="不存在"):
        store.remove_user("cc", "admin")
    # 只剩一个可用管理员时不许删
    store.create_user("root2", "long-enough", "admin", None)
    store.set_enabled("root2", False)
    with pytest.raises(UserError, match="最后一个"):
        store.remove_user("admin", "root2")
    store.set_enabled("root2", True)
    store.remove_user("admin", "root2")  # 现在有两个可用管理员，可以删


def test_to_public_strips_hash(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    store.create_user("cc", "long-enough", "member", "member-1")
    public = store.list_users()
    assert all("passwordHash" not in user for user in public)
    assert {user["username"] for user in public} == {"admin", "cc"}


def test_corrupt_file_raises(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    store.path.write_text("{not json", encoding="utf-8")
    with pytest.raises(UserError, match="JSON"):
        store.load()


def test_file_layout(tmp_path):
    store = make_store(tmp_path)
    store.bootstrap(PASSWORD)
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert isinstance(data, list) and data[0]["role"] == "admin"
