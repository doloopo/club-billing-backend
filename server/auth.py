"""登录限速与常量时间比较。"""

import hmac
import threading
import time

__all__ = ["AttemptLimiter", "constant_time_equals"]


def constant_time_equals(expected: str, actual: str) -> bool:
    return hmac.compare_digest(expected.encode("utf-8"), actual.encode("utf-8"))


class AttemptLimiter:
    """按 key 记录连续失败次数；达到阈值后锁定一段时间。

    纯内存实现，重启即清零。适合单实例部署的小服务。
    """

    def __init__(self, max_failures: int = 5, lock_seconds: float = 60.0):
        self.max_failures = max_failures
        self.lock_seconds = lock_seconds
        self._state = {}  # key -> [failures, locked_until]
        self._lock = threading.Lock()

    def allowed(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            state = self._state.get(key)
            if state is None:
                return True
            failures, locked_until = state
            if locked_until and now < locked_until:
                return False
            if locked_until and now >= locked_until:
                # 锁定期已过：清掉旧状态，从零开始计数。
                self._state.pop(key, None)
            return True

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            failures, locked_until = self._state.get(key, [0, 0.0])
            failures += 1
            if failures >= self.max_failures:
                self._state[key] = [0, now + self.lock_seconds]
            else:
                self._state[key] = [failures, locked_until]
            if len(self._state) > 4096:
                self._prune(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._state.pop(key, None)

    def _prune(self, now: float) -> None:
        dead = [key for key, (_, until) in self._state.items() if until and until < now]
        for key in dead:
            self._state.pop(key, None)
