"""俱乐部账本后端：托管静态前端 + 账本 API。

安全模型：服务器存明文账本；管理员密码登录后才能读写完整账本；
看板数据可选共享密码（VIEWER_PASSWORD），服务端校验。
会话使用 starlette SessionMiddleware 的签名 cookie（SameSite=Lax 也顺带挡了 CSRF）。
"""

import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from .auth import AttemptLimiter, constant_time_equals
from .ledger import LedgerError, validate_ledger
from .store import EMPTY_LEDGER, LedgerStore, StaleRevision

_BASE_DIR = Path(__file__).resolve().parent.parent
_SESSION_MAX_AGE = 7 * 24 * 60 * 60  # 一周免重复登录


class _PasswordBody(BaseModel):
    password: str


class _SaveLedgerBody(BaseModel):
    revision: int = Field(ge=0)
    ledger: dict


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def create_app(
    *,
    data_dir=None,
    static_dir=None,
    secret_key=None,
    admin_password=None,
    viewer_password=None,
    cookie_secure=None,
) -> FastAPI:
    """构建应用。参数留空时从环境变量读取（见 .env.example）。"""
    data_path = Path(data_dir) if data_dir is not None else Path(
        os.environ.get("BILLING_DATA_DIR") or (_BASE_DIR / "data"))
    static_path = Path(static_dir) if static_dir is not None else Path(
        os.environ.get("BILLING_STATIC_DIR") or (_BASE_DIR / "billing"))
    secret = secret_key if secret_key is not None else os.environ.get("SECRET_KEY", "")
    admin_pw = admin_password if admin_password is not None else os.environ.get("ADMIN_PASSWORD", "")
    if viewer_password is not None:
        viewer_pw = viewer_password or None
    else:
        viewer_pw = os.environ.get("VIEWER_PASSWORD", "").strip() or None
    secure = cookie_secure if cookie_secure is not None else _env_flag("COOKIE_SECURE")

    if not secret:
        raise RuntimeError("未设置 SECRET_KEY。请生成一个随机密钥，例如：openssl rand -hex 32")
    if not admin_pw:
        raise RuntimeError("未设置 ADMIN_PASSWORD（管理员登录密码）。")

    store = LedgerStore(data_path)
    admin_limiter = AttemptLimiter()
    viewer_limiter = AttemptLimiter()

    app = FastAPI(title="俱乐部账本", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie="billing_session",
        max_age=_SESSION_MAX_AGE,
        same_site="lax",
        https_only=secure,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    def client_key(request: Request, scope: str) -> str:
        host = request.client.host if request.client else "unknown"
        return f"{scope}:{host}"

    def is_admin(request: Request) -> bool:
        return request.session.get("admin") is True

    def unauthorized() -> JSONResponse:
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    # ---- 公开 / 看板 ----

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/ledger")
    def get_ledger(request: Request):
        if viewer_pw is not None and request.session.get("viewer") is not True:
            return JSONResponse({"error": "viewer_password_required"}, status_code=401)
        try:
            ledger = store.load_ledger()
        except LedgerError as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        if ledger is None:
            ledger = EMPTY_LEDGER
        return JSONResponse(ledger, headers={"Cache-Control": "no-store"})

    @app.post("/api/viewer/unlock")
    def viewer_unlock(body: _PasswordBody, request: Request):
        if viewer_pw is None:
            return {"ok": True}
        key = client_key(request, "viewer")
        if not viewer_limiter.allowed(key):
            return JSONResponse({"error": "尝试次数过多，请稍后再试。"}, status_code=429)
        if not constant_time_equals(viewer_pw, body.password):
            viewer_limiter.record_failure(key)
            return JSONResponse({"error": "密码不正确。"}, status_code=401)
        viewer_limiter.reset(key)
        request.session["viewer"] = True
        return {"ok": True}

    # ---- 管理端 ----

    @app.post("/api/admin/login")
    def admin_login(body: _PasswordBody, request: Request):
        key = client_key(request, "admin")
        if not admin_limiter.allowed(key):
            return JSONResponse({"error": "尝试次数过多，请稍后再试。"}, status_code=429)
        if not constant_time_equals(admin_pw, body.password):
            admin_limiter.record_failure(key)
            return JSONResponse({"error": "密码不正确。"}, status_code=401)
        admin_limiter.reset(key)
        request.session["admin"] = True
        return {"ok": True}

    @app.post("/api/admin/logout")
    def admin_logout(request: Request):
        request.session.clear()
        return {"ok": True}

    @app.get("/api/admin/ledger")
    def get_admin_ledger(request: Request):
        if not is_admin(request):
            return unauthorized()
        try:
            revision, ledger = store.load_state()
        except LedgerError as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        return JSONResponse(
            {"revision": revision, "ledger": ledger},
            headers={"Cache-Control": "no-store"},
        )

    @app.put("/api/admin/ledger")
    def put_admin_ledger(body: _SaveLedgerBody, request: Request):
        if not is_admin(request):
            return unauthorized()
        try:
            normalized = validate_ledger(body.ledger)
        except LedgerError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        try:
            new_revision = store.save(normalized, body.revision)
        except StaleRevision as exc:
            return JSONResponse(
                {"error": "stale_revision", "currentRevision": exc.current_revision},
                status_code=409,
            )
        return {"revision": new_revision}

    # ---- 静态前端 ----
    # API 和 /admin 先注册、静态目录最后挂载；全部使用相对路径引用，
    # 因此挂在子域名或去掉前缀的子路径后面都能直接工作。

    @app.get("/admin", include_in_schema=False)
    def admin_page():
        return FileResponse(static_path / "admin.html")

    if static_path.is_dir():
        app.mount("/", StaticFiles(directory=str(static_path), html=True), name="static")

    return app


app = create_app()
