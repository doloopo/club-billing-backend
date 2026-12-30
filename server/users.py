"""用户账户存储：PBKDF2 口令哈希、账户 CRUD、首次启动引导。

账户存在 data/users.json（挂载卷，不进 git），密码绝不存明文：
每账户一条 pbkdf2_sha256$迭代次数$盐$哈希 记录（盐为每账户独立随机值）。
首次启动若无账户文件，用环境变量 ADMIN_PASSWORD 种出 admin 账户；
之后的登录一律查账户文件——修改环境变量不影响已存在的账户。

authVersion：每次重置密码或禁用时 +1。会话里存签发时的 authVersion，
check_session 不一致即失效，保证重置密码/禁用后旧会话立刻作废。
"""

import hashlib
import hmac
import json
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

from .store import atomic_write

__all__ = ["MIN_PASSWORD_LENGTH", "UserError", "UserStore", "hash_password", "verify_password"]

PBKDF2_ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 8
MAX_PBKDF2_ITERATIONS = 4_000_000  # 防御文件被篡改成天文数字迭代导致校验卡死
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")


class UserError(Exception):
    """账户数据不合法或操作冲突（message 面向用户，可直接展示）。"""


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


# 用户不存在时也做一次等价计算，让「用户不存在」与「密码错误」的响应时间一致。
_DUMMY_HASH = hash_password(" ")


def verify_password(password: str, encoded: str) -> bool:
    """校验口令；格式错误的哈希一律返回 False，不抛异常。"""
    try:
        algorithm, iterations_text, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iterations_text)
        if not (1 <= iterations <= MAX_PBKDF2_ITERATIONS):
            return False
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), iterations)
    except (AttributeError, TypeError, ValueError):
        return False
    return hmac.compare_digest(actual, expected)


class UserStore:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "users.json"
        self._lock = threading.Lock()

    # ---- 文件 ----

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> list:
        try:
            with open(self.path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
        except OSError as exc:
            raise UserError(f"无法读取 users.json：{exc}") from exc
        except ValueError as exc:
            raise UserError(f"users.json 不是有效的 JSON 文件：{exc}") from exc
        if not isinstance(data, list):
            raise UserError("users.json 必须是账户列表。")
        for user in data:
            if not isinstance(user, dict) or not isinstance(user.get("username"), str) \
                    or not isinstance(user.get("passwordHash"), str):
                raise UserError("users.json 里有格式不完整的账户记录。")
        return data

    def _write(self, users: list) -> None:
        atomic_write(self.path, json.dumps(users, ensure_ascii=False, indent=2) + "\n")

    # ---- 引导 ----

    def bootstrap(self, admin_password: str) -> None:
        """创建初始账户文件：一个 admin 账户。只在文件不存在时允许。"""
        if not admin_password:
            raise UserError("初始管理员密码不能为空。")
        with self._lock:
            if self.path.exists():
                raise UserError("users.json 已存在，跳过引导。")
            admin = {
                "username": "admin",
                "role": "admin",
                "memberId": None,
                "passwordHash": hash_password(admin_password),
                "authVersion": 1,
                "disabled": False,
                "createdAt": _now_iso(),
            }
            self._write([admin])

    # ---- 查询 ----

    def list_users(self) -> list:
        with self._lock:
            return [self.to_public(user) for user in self.load()]

    def check_session(self, username: str, auth_version):
        """会话有效性：账户存在、未禁用、authVersion 一致。返回账户公开信息或 None。"""
        with self._lock:
            users = self.load()
            user = self._find(users, username or "")
        if user is None or user.get("disabled") is True:
            return None
        try:
            current = int(user.get("authVersion", 1))
            if current != int(auth_version):
                return None
        except (TypeError, ValueError):
            return None
        return self.to_public(user)

    # ---- 登录 ----

    def verify_login(self, username: str, password: str):
        """成功返回账户公开信息；失败（密码错/账户禁用/不存在）返回 None。"""
        with self._lock:
            users = self.load()
            user = self._find(users, username or "")
        if user is None:
            verify_password(password or "", _DUMMY_HASH)
            return None
        if not verify_password(password or "", user["passwordHash"]):
            return None
        if user.get("disabled") is True:
            return None
        return self.to_public(user)

    # ---- 管理 ----

    def create_user(self, username: str, password: str, role: str = "member", member_id=None) -> dict:
        username = (username or "").strip()
        if not USERNAME_RE.fullmatch(username):
            raise UserError("用户名只能包含字母、数字、下划线、点和短横线，长度 1-32。")
        if len(password or "") < MIN_PASSWORD_LENGTH:
            raise UserError(f"密码至少需要 {MIN_PASSWORD_LENGTH} 个字符。")
        if role not in ("admin", "member"):
            raise UserError("角色必须是 admin 或 member。")
        member_id = (member_id or "").strip() or None
        if role == "member" and not member_id:
            raise UserError("成员账户必须绑定一位账本成员。")
        with self._lock:
            users = self.load()
            if self._find(users, username) is not None:
                raise UserError(f"用户名“{username}”已存在。")
            user = {
                "username": username,
                "role": role,
                "memberId": member_id,
                "passwordHash": hash_password(password),
                "authVersion": 1,
                "disabled": False,
                "createdAt": _now_iso(),
            }
            users.append(user)
            self._write(users)
        return self.to_public(user)

    def set_password(self, username: str, password: str) -> dict:
        if len(password or "") < MIN_PASSWORD_LENGTH:
            raise UserError(f"密码至少需要 {MIN_PASSWORD_LENGTH} 个字符。")
        with self._lock:
            users = self.load()
            user = self._find(users, username or "")
            if user is None:
                raise UserError("账户不存在。")
            user["passwordHash"] = hash_password(password)
            user["authVersion"] = int(user.get("authVersion", 1)) + 1
            self._write(users)
        return self.to_public(user)

    def set_enabled(self, username: str, enabled: bool) -> dict:
        with self._lock:
            users = self.load()
            user = self._find(users, username or "")
            if user is None:
                raise UserError("账户不存在。")
            user["disabled"] = not enabled
            if not enabled:
                # 禁用即作废旧会话；重新启用也要求重新登录。
                user["authVersion"] = int(user.get("authVersion", 1)) + 1
            self._write(users)
        return self.to_public(user)

    def remove_user(self, username: str, actor_username: str) -> None:
        with self._lock:
            users = self.load()
            user = self._find(users, username or "")
            if user is None:
                raise UserError("账户不存在。")
            if user["username"] == actor_username:
                raise UserError("不能删除自己的账户。")
            if user["role"] == "admin":
                enabled_admins = [item for item in users
                                  if item.get("role") == "admin" and item.get("disabled") is not True]
                if len(enabled_admins) == 1 and enabled_admins[0] is user:
                    raise UserError("不能删除最后一个可用的管理员账户。")
            users.remove(user)
            self._write(users)

    # ---- 工具 ----

    @staticmethod
    def _find(users: list, username: str):
        """按用户名查账户（大小写不敏感）；不存在返回 None。"""
        target = username.strip().lower()
        for user in users:
            if user.get("username", "").strip().lower() == target:
                return user
        return None

    @staticmethod
    def to_public(user: dict) -> dict:
        """脱敏视图：绝不包含 passwordHash（authVersion 供会话校验用，不是秘密）。"""
        return {key: user.get(key) for key in
                ("username", "role", "memberId", "authVersion", "disabled", "createdAt")}
