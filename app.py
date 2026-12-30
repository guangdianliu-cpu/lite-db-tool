"""DB Tool — local Oracle (SID), MySQL & PostgreSQL SQL client.

Start it with run.py (or `python app.py`): see run.py for launcher options.

This module only assembles the FastAPI app (middleware, error handlers, static files);
the real work lives in the `dbtool` package:

    dbtool/config.py      paths & tunables          dbtool/pools.py      DB connectors & pools
    dbtool/drivers.py     optional DB drivers       dbtool/sessions.py   warm pool cache + session
    dbtool/errors.py      ToolError + hints         dbtool/sqlutil.py    SQL classify / cell format
    dbtool/models.py      request models            dbtool/routes.py     /api/* endpoints
    dbtool/history.py     saved connections         dbtool/backends/     oracle / mysql / postgres
"""

from __future__ import annotations

import os
import sys
import threading
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from dbtool.config import APP_ID, APP_VERSION, STATIC_DIR, log
from dbtool.drivers import CLIENT_ERROR, MYSQL_ERROR, PG_ERROR
from dbtool.errors import ToolError
from dbtool.routes import router

# Re-exported for run.py, which reports driver problems and the version at startup.
__all__ = ["app", "APP_VERSION", "CLIENT_ERROR", "MYSQL_ERROR", "PG_ERROR", "SHUTDOWN_HOOK"]

# Set by run.py so /api/shutdown can stop uvicorn gracefully.
SHUTDOWN_HOOK: Callable[[], None] | None = None

app = FastAPI(title="DB Tool (Oracle / MySQL / PostgreSQL)")
# Only answer to local host names: a DNS-rebinding page cannot read saved connections.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


_STALE_PAGE_HINT = "DB Tool 已升级：先把编辑器里的 SQL 复制保存，再按 Ctrl+F5 刷新页面"


@app.middleware("http")
async def require_app_header(request: Request, call_next):
    """API calls need a custom header, which cross-site forms/fetches cannot send.

    The page from before 1.1 (still in browser caches) doesn't send it either: tell it to
    reload and drop the stale cached copy. /api/status stays open for run.py's probe.
    """
    path = request.url.path
    if path.startswith("/api/") and path != "/api/status" and request.headers.get("x-requested-with") != APP_ID:
        headers = {"Clear-Site-Data": '"cache"'}
        if request.method == "GET" and path == "/api/connection-history":
            stale = {"name": "⚠ " + _STALE_PAGE_HINT, "host": "-", "port": 0, "sid": "-", "user": "-", "password": ""}
            return JSONResponse([stale], headers=headers)
        return JSONResponse({"detail": _STALE_PAGE_HINT, "code": "stale_page"}, status_code=403, headers=headers)
    return await call_next(request)


@app.exception_handler(ToolError)
async def _tool_error(_: Request, exc: ToolError):
    return JSONResponse({"detail": exc.message, "code": exc.code, **exc.extra}, status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError):
    parts = []
    for err in exc.errors():
        field = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
        parts.append(f"{field}: {err.get('msg')}")
    return JSONResponse({"detail": "参数不正确：" + "；".join(parts), "code": "invalid"}, status_code=422)


class _RevalidatedStaticFiles(StaticFiles):
    """CSS/JS must be revalidated (ETag) on every load, or an update could pair new HTML with old scripts."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/static", _RevalidatedStaticFiles(directory=STATIC_DIR), name="static")
app.include_router(router)


@app.get("/")
def index():
    # no-cache: after an update the browser must not keep serving the old page.
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-cache"})


@app.post("/api/shutdown")
def shutdown():
    if SHUTDOWN_HOOK is None:
        raise ToolError("当前启动方式不支持远程停止，请直接关闭运行窗口")
    log.info("收到停止请求，正在退出")
    threading.Timer(0.2, SHUTDOWN_HOOK).start()
    return {"ok": True}


if __name__ == "__main__":
    import run

    raise SystemExit(run.main(app_module=sys.modules[__name__]))
