"""俱乐部账本后端：托管静态前端 + 账本 API。

安全模型：服务器存明文账本；管理员密码登录后才能读写完整账本；
看板数据可选共享密码（VIEWER_PASSWORD），服务端校验。
会话使用 starlette SessionMiddleware 的签名 cookie（SameSite=Lax 也顺带挡了 CSRF）。

用量同步：CPA_MANAGEMENT_KEY 配置后，管理面板可手动/定时拉取 CPA 请求事件
并填写实际用量（server.cpa）；调度器是单进程后台线程，间隔到点即跑。
"""

import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from . import cpa
from .auth import AttemptLimiter, constant_time_equals
from .ledger import LedgerError, validate_ledger
from .store import EMPTY_LEDGER, LedgerStore, StaleRevision
from .sync_state import SyncState

_BASE_DIR = Path(__file__).resolve().parent.parent
_SESSION_MAX_AGE = 7 * 24 * 60 * 60  # 一周免重复登录
_SYNC_POLL_SECONDS = 30  # 调度器醒来检查间隔

logger = logging.getLogger("billing.sync")


class _PasswordBody(BaseModel):
    password: str


class _SaveLedgerBody(BaseModel):
    revision: int = Field(ge=0)
    ledger: dict


class _SyncRunBody(BaseModel):
    days: int | None = Field(default=None, ge=1, le=31)
    cycle: int | None = Field(default=None, ge=1)
    noNewCycle: bool | None = None


class _SyncSettingsBody(BaseModel):
    autoEnabled: bool
    intervalMinutes: int = Field(ge=1, le=10080)
    days: int = Field(ge=1, le=366)
    noNewCycle: bool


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
    cpa_base_url=None,
    cpa_management_key=None,
    fetch_events=None,
    with_scheduler=True,
) -> FastAPI:
    """构建应用。参数留空时从环境变量读取（见 .env.example）。

    cpa_* 与 fetch_events 供测试注入：fetch_events 不传则用 cpa.fetch_events。
    with_scheduler=False 用于测试，避免后台调度线程干扰。
    """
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
    cpa_url = cpa_base_url if cpa_base_url is not None else (
        os.environ.get("CPA_BASE_URL", "").strip() or None)
    cpa_key = cpa_management_key if cpa_management_key is not None else (
        os.environ.get("CPA_MANAGEMENT_KEY", "").strip() or None)
    fetch = fetch_events or cpa.fetch_events
    cpa_enabled = bool(cpa_key)

    if not secret:
        raise RuntimeError("未设置 SECRET_KEY。请生成一个随机密钥，例如：openssl rand -hex 32")
    if not admin_pw:
        raise RuntimeError("未设置 ADMIN_PASSWORD（管理员登录密码）。")

    store = LedgerStore(data_path)
    sync_state = SyncState(data_path)
    admin_limiter = AttemptLimiter()
    viewer_limiter = AttemptLimiter()

    # ---- 用量同步：后台任务 + 调度器 ----
    # 手动与自动共用一个任务入口；同一时刻只允许一个同步在跑。
    # 保存走 store.save 的 revision 乐观锁：期间管理员保存过账本则本次放弃。

    def run_sync_job(days, cycle_override, no_new_cycle, trigger):
        def on_progress(loaded, total):
            sync_state.set_progress(loaded, total)

        def apply_and_save():
            revision, raw = store.load_state()
            final, report = cpa.apply_usage(csv_text, raw, cycle_override, no_new_cycle)
            new_revision = store.save(final, revision)
            return report, new_revision

        started_at = datetime.now(timezone.utc)
        logger.info("用量同步开始（%s，%s 天）", trigger, days)
        try:
            entries = fetch(days, on_progress=on_progress)
            if not entries:
                sync_state.finish_run(
                    ok=True, error=None, trigger=trigger, days=days, cycle=cycle_override,
                    report={"note": "该时间范围内没有事件。", "applied": []},
                )
                return
            csv_text = cpa.build_event_csv(entries)
            try:
                report, new_revision = apply_and_save()
            except StaleRevision:
                # 管理员刚好保存过：基于最新账本重试一次。
                time.sleep(2)
                report, new_revision = apply_and_save()
            report = {**report, "revision": new_revision}
            sync_state.finish_run(
                ok=True, error=None, trigger=trigger, days=days, cycle=cycle_override,
                report=report,
            )
            logger.info("用量同步完成（%s），版本 %s", trigger, new_revision)
        except StaleRevision:
            sync_state.finish_run(
                ok=False, error="账本正被编辑，本次同步已跳过；将在下次到点时重试。",
                trigger=trigger, days=days, cycle=cycle_override, report=None,
            )
        except (cpa.CpaError, LedgerError) as exc:
            sync_state.finish_run(
                ok=False, error=str(exc), trigger=trigger, days=days, cycle=cycle_override,
                report=None,
            )
        except Exception as exc:  # 后台线程兜底，不让异常静默丢失
            logger.exception("用量同步异常")
            sync_state.finish_run(
                ok=False, error=f"同步失败：{exc}", trigger=trigger, days=days,
                cycle=cycle_override, report=None,
            )
        finally:
            sync_state.clear_running()

    def start_sync_job(days, cycle_override, no_new_cycle, trigger):
        if not sync_state.mark_running():
            return False
        thread = threading.Thread(
            target=run_sync_job,
            args=(days, cycle_override, no_new_cycle, trigger),
            daemon=True,
        )
        thread.start()
        return True

    def maybe_auto_sync():
        if not cpa_enabled:
            return
        snapshot = sync_state.status()
        if snapshot["running"] or not snapshot["settings"]["autoEnabled"]:
            return
        last = snapshot["lastRun"]
        if last and last.get("at"):
            try:
                started = datetime.fromisoformat(last["at"])
            except ValueError:
                started = None
            if started is not None:
                elapsed = (datetime.now(timezone.utc) - started).total_seconds()
                if elapsed < snapshot["settings"]["intervalMinutes"] * 60:
                    return
        logger.info("自动用量同步到点，启动任务")
        settings = snapshot["settings"]
        start_sync_job(settings["days"], None, settings["noNewCycle"], "auto")

    def scheduler_loop(stop_event):
        while not stop_event.wait(_SYNC_POLL_SECONDS):
            try:
                maybe_auto_sync()
            except Exception:
                logger.exception("自动同步调度异常")

    stop_scheduler = threading.Event()

    @asynccontextmanager
    async def lifespan(_app):
        if with_scheduler:
            thread = threading.Thread(target=scheduler_loop, args=(stop_scheduler,), daemon=True)
            thread.start()
        yield
        stop_scheduler.set()

    app = FastAPI(
        title="俱乐部账本", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan,
    )
    # 测试与调试用的应用级引用（路由闭包之外也能访问）。
    app.state.store = store
    app.state.sync_state = sync_state
    app.state.start_sync_job = start_sync_job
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
        payload = dict(ledger)
        last = sync_state.last_run()
        if last:
            # 多余的键会被前端 Billing.readLedger 忽略，向后兼容。
            payload["lastSyncAt"] = last.get("at")
            payload["lastSyncOk"] = last.get("ok")
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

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

    # ---- 用量同步（管理端） ----

    def sync_unavailable():
        return JSONResponse(
            {"error": "sync_disabled", "message": "同步功能未启用：请先在环境变量中配置 CPA_MANAGEMENT_KEY。"},
            status_code=503,
        )

    @app.get("/api/admin/sync")
    def get_sync_status(request: Request):
        if not is_admin(request):
            return unauthorized()
        if not cpa_enabled:
            return sync_unavailable()
        return sync_state.status()

    @app.post("/api/admin/sync")
    def post_sync_run(body: _SyncRunBody, request: Request):
        if not is_admin(request):
            return unauthorized()
        if not cpa_enabled:
            return sync_unavailable()
        settings = sync_state.settings()
        days = settings["days"] if body.days is None else body.days
        no_new_cycle = settings["noNewCycle"] if body.noNewCycle is None else body.noNewCycle
        # mark_running 与任务启动是原子的：POST 返回时前端轮询必然看到 running=true。
        if not start_sync_job(days, body.cycle, no_new_cycle, "manual"):
            return JSONResponse({"error": "sync_running", "message": "已有同步在进行中。"}, status_code=409)
        return {"started": True, "days": days, "cycle": body.cycle, "noNewCycle": no_new_cycle}

    @app.put("/api/admin/sync/settings")
    def put_sync_settings(body: _SyncSettingsBody, request: Request):
        if not is_admin(request):
            return unauthorized()
        if not cpa_enabled:
            return sync_unavailable()
        settings = sync_state.save_settings(body.model_dump())
        return {"ok": True, "settings": settings}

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
