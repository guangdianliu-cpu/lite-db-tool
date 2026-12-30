"""DB Tool — local Oracle (SID), MySQL & PostgreSQL SQL client.

Start it with run.py (or `python app.py`): see run.py for launcher options.
"""

from __future__ import annotations

import atexit
import csv
import hashlib
import io
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any, Callable, Iterator, Literal

import oracledb
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

try:
    import pymysql
    import pymysql.cursors
    from pymysql.constants import FIELD_TYPE as MYSQL_FIELD_TYPE

    MYSQL_ERROR = ""
except Exception as exc:  # noqa: BLE001 — Oracle still works without PyMySQL
    pymysql = None  # type: ignore[assignment]
    MYSQL_FIELD_TYPE = None  # type: ignore[assignment]
    MYSQL_ERROR = str(exc)

import pg_backend

PG_ERROR = pg_backend.PG_ERROR

APP_ID = "oracledb-tool"
APP_VERSION = "1.3"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HISTORY_FILE = os.path.join(BASE_DIR, "connections.json")
CLIENT_DIR = os.path.join(BASE_DIR, "lib", "instantclient_19_29")
STATIC_DIR = os.path.join(BASE_DIR, "static")
HISTORY_LIMIT = 20

# Small local pool: keep 1 warm connection, grow to 4 under load.
POOL_MIN = 1
POOL_MAX = 4
POOL_INCREMENT = 1
POOL_WAIT_MS = 10_000  # give up instead of hanging when all connections are busy
CONNECT_TIMEOUT_S = 8  # unreachable host / VPN down: fail fast instead of ~60s
POOL_CACHE_MAX = 6  # keep recent DB pools warm for instant switching
POOL_IDLE_RECHECK_S = 45.0  # re-verify cached pool with SELECT 1 after idle gap
SCHEMA_CACHE_TTL_S = 300.0  # cache serialized /api/schema bytes for 5 min
SCHEMA_CACHE_MAX = 12
MYSQL_COUNT_TIMEOUT_S = 3.0  # avoid hanging on MySQL 5.6 derived-table materialization

CELL_MAX_CHARS = 10_000  # per cell in the grid; export keeps full values
EXPORT_MAX_ROWS = 200_000

log = logging.getLogger("oracledb_tool")

# Set by run.py so /api/shutdown can stop uvicorn gracefully.
SHUTDOWN_HOOK: Callable[[], None] | None = None

CLIENT_ERROR = ""
try:
    oracledb.init_oracle_client(lib_dir=CLIENT_DIR)
except Exception as exc:  # noqa: BLE001 — reported by run.py and /api/status
    CLIENT_ERROR = str(exc)

# Exact NUMBER values (amounts must not turn into 1.2345678901234568e+16),
# CLOB/BLOB fetched as str/bytes instead of LOB locators.
oracledb.defaults.fetch_decimals = True
oracledb.defaults.fetch_lobs = False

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


# ── Errors ──────────────────────────────────────────────


class ToolError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "error", **extra: Any):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra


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


_ERROR_HINTS = {
    # 连接
    "ORA-01017": "用户名或密码错误",
    "ORA-28000": "账号已被锁定，请联系 DBA 解锁",
    "ORA-28001": "密码已过期，需要先修改密码",
    "ORA-12505": "SID 不对：监听器上没有这个 SID（本工具按 SID 连接，不是服务名）",
    "ORA-12514": "服务名不存在：监听器上没有这个服务",
    "ORA-12541": "连不上数据库监听：主机或端口不对，或者监听没有启动",
    "ORA-12543": "目标主机不可达：检查网络 / VPN",
    "ORA-12545": "找不到主机：主机名或 IP 写错了",
    "ORA-12170": "连接超时：检查网络 / VPN，以及主机和端口",
    "ORA-12535": "连接超时：检查网络 / VPN，以及主机和端口",
    "ORA-12537": "连接被关闭：可能被防火墙拦截，或者数据库拒绝了连接",
    "ORA-12516": "数据库连接数已满，稍后再试",
    "ORA-12519": "数据库连接数已满，稍后再试",
    "ORA-12520": "数据库连接数已满，稍后再试",
    "ORA-01034": "数据库没有启动",
    "ORA-01033": "数据库正在启动或关闭，稍后再试",
    "ORA-03113": "和数据库的连接断开了，请重新执行",
    "ORA-03114": "和数据库的连接断开了，请重新连接",
    "ORA-03135": "和数据库的连接断开了，请重新连接",
    "DPI-1080": "和数据库的连接断开了，请重新连接",
    "DPY-4011": "和数据库的连接断开了，请重新执行",
    "DPY-6005": "连不上数据库：检查网络 / VPN，以及主机和端口",
    "DPI-1047": "找不到 Oracle Instant Client（lib\\instantclient_19_29 缺失或损坏）",
    "DPY-3010": "Instant Client 没有加载成功，当前模式连不了这个版本的数据库（11g 必须用 Instant Client）",
    "ORA-24457": "连接都在忙（可能有慢查询在跑），稍后再试，或者先取消正在执行的查询",
    "DPY-4005": "连接都在忙（可能有慢查询在跑），稍后再试，或者先取消正在执行的查询",
    # 执行
    "ORA-01013": "已取消执行",
    "ORA-00942": "表或视图不存在，或者当前用户没有权限（别的用户的表要写成 用户名.表名）",
    "ORA-00904": "字段名不存在：检查列名拼写，以及表别名是否写对",
    "ORA-00918": "列名不明确：多表查询时给同名列加上表别名前缀",
    "ORA-00933": "SQL 没有正确结束：检查是否有多余的关键字、逗号或分号",
    "ORA-00936": "缺少表达式：检查 SELECT 列表或 WHERE 条件是否写完整",
    "ORA-00907": "缺少右括号：检查括号是否成对",
    "ORA-00923": "缺少 FROM 关键字：检查 SELECT 列表里的逗号和引号",
    "ORA-00911": "无效字符：一次只能执行一条语句，检查是否混入了分号或中文标点",
    "ORA-00900": "无效的 SQL 语句",
    "ORA-00905": "缺少关键字：检查语法",
    "ORA-00979": "不是 GROUP BY 表达式：SELECT 里的非聚合列都要写进 GROUP BY",
    "ORA-00937": "不是单组分组函数：用了聚合函数时，其他列要写进 GROUP BY",
    "ORA-00932": "数据类型不一致：比较或运算的两边类型不同",
    "ORA-01722": "无效数字：把非数字的字符串当成数字比较或转换了",
    "ORA-01861": "日期格式不匹配：用 TO_DATE('2026-10-23', 'YYYY-MM-DD') 写明格式",
    "ORA-01843": "无效的月份：日期格式不匹配，用 TO_DATE(…, 'YYYY-MM-DD') 写明格式",
    "ORA-01830": "日期格式不匹配：字符串比格式长，用 TO_DATE 写明完整格式",
    "ORA-01840": "日期值不够长：检查日期字符串和格式",
    "ORA-01858": "日期里有非数字字符：检查日期字符串和格式",
    "ORA-01438": "数值超出字段精度",
    "ORA-12899": "值太长，超出字段长度",
    "ORA-01400": "不能插入空值：有必填字段没有给值",
    "ORA-00001": "违反唯一约束：已存在相同主键 / 唯一键的数据",
    "ORA-02291": "违反外键约束：引用的父记录不存在",
    "ORA-02292": "违反外键约束：还有子记录引用这条数据",
    "ORA-01031": "权限不足",
    "ORA-00054": "资源正忙：数据被其他会话锁住了，稍后再试",
    "ORA-01427": "子查询返回了多行：把 = 换成 IN，或者让子查询只返回一行",
    "ORA-01476": "除数为零",
    "ORA-01652": "临时表空间不足：查询太大，加条件缩小范围",
    "ORA-01555": "快照过旧：查询时间太长，缩小范围后重试",
    "ORA-06550": "PL/SQL 编译错误：检查语法",
}

_ERROR_CODE = re.compile(r"\b(ORA|DPY|DPI)-(\d{4,5})\b")

_MYSQL_ERROR_HINTS = {
    # 连接
    1045: "用户名或密码错误，或者当前 IP 没有访问权限",
    1044: "当前用户没有访问这个数据库的权限",
    1049: "数据库不存在：检查数据库名称拼写",
    1040: "数据库连接数已满，稍后再试",
    1130: "当前主机（IP）不被允许连接这台 MySQL，请联系 DBA 授权",
    2003: "连不上 MySQL：检查网络 / VPN，以及主机和端口",
    2005: "找不到主机：主机名或 IP 写错了",
    2006: "和 MySQL 的连接断开了，请重新执行",
    2013: "执行期间和 MySQL 的连接断开了，请重新执行",
    2026: "SSL 连接失败：检查服务器是否要求 SSL",
    3159: "服务器要求安全传输（SSL），当前连接未启用 SSL",
    # 执行
    1317: "已取消执行",
    1146: "表不存在：检查表名拼写、大小写，或是否需要写成 库名.表名",
    1054: "字段名不存在：检查列名拼写，以及表别名是否写对",
    1052: "列名不明确：多表查询时给同名列加上表别名前缀",
    1064: "SQL 语法错误：检查关键字、逗号、引号或是否多写了分号",
    1142: "权限不足：当前账号没有执行该操作的权限",
    1062: "违反唯一约束：已存在相同主键 / 唯一键的数据",
    1048: "不能插入空值：有必填字段没有给值",
    1406: "值太长，超出字段长度",
    1264: "数值超出字段范围",
    1292: "数据格式不正确（如日期或数字格式不匹配）",
    1451: "违反外键约束：还有子记录引用这条数据",
    1452: "违反外键约束：引用的父记录不存在",
    1205: "等待锁超时：数据被其他会话锁住了，稍后再试",
    1213: "发生死锁，请重新执行",
    1242: "子查询返回了多行：把 = 换成 IN，或者让子查询只返回一行",
    1055: "不是 GROUP BY 表达式（only_full_group_by）：SELECT 里的非聚合列要写进 GROUP BY",
    1060: "结果中有重复列名，请给重复列起不同的别名",
    1248: "派生表（子查询）必须指定别名，例如 FROM (...) AS t",
}


def db_error(exc: Exception, db_type: str = "oracle") -> ToolError:
    """Chinese hint for common Oracle / MySQL / PostgreSQL errors; original text stays available."""
    raw = str(exc).strip() or exc.__class__.__name__
    if db_type == "postgres" or pg_backend.is_pg_error(exc):
        msg, code, raw_msg, db_code = pg_backend.parse_pg_error(exc)
        return ToolError(msg, code=code, raw=raw_msg, ora=db_code)

    is_mysql = db_type == "mysql" or (pymysql is not None and isinstance(exc, pymysql.MySQLError))
    if is_mysql:
        errno = exc.args[0] if getattr(exc, "args", None) and isinstance(exc.args[0], int) else None
        code = f"MYSQL-{errno}" if errno is not None else ""
        if errno == 1317:
            return ToolError("已取消执行", code="cancelled", raw=raw, ora=code)
        hint = _MYSQL_ERROR_HINTS.get(errno, "") if errno is not None else ""
        if errno == 2003 and "timed out" in raw.lower():
            hint = "连接超时：检查网络 / VPN，以及主机和端口"
        first_line = raw.splitlines()[0]
        return ToolError(hint or first_line, code="db_error", raw=raw, ora=code)

    m = _ERROR_CODE.search(raw)
    code = f"{m.group(1)}-{m.group(2)}" if m else ""
    if code == "ORA-01013":
        return ToolError("已取消执行", code="cancelled", raw=raw, ora=code)
    hint = _ERROR_HINTS.get(code, "")
    first_line = raw.splitlines()[0]
    return ToolError(hint or first_line, code="db_error", raw=raw, ora=code)


# ── Models ──────────────────────────────────────────────


def _normalize_db_type(v: Any) -> str:
    s = str(v or "oracle").strip().lower()
    if s in ("postgresql", "pg", "postgres"):
        return "postgres"
    if s in ("mysql", "mariadb"):
        return "mysql"
    return "oracle"


class ConnInfo(BaseModel):
    db_type: Literal["oracle", "mysql", "postgres"] = "oracle"
    name: str = ""
    host: str = ""
    port: int | None = Field(default=None, ge=1, le=65535)
    sid: str = ""
    database: str = ""
    user: str = ""
    # Empty → use the password saved for the same target.
    password: str = ""
    read_only: bool = False

    @field_validator("db_type", mode="before")
    @classmethod
    def _norm_db_type(cls, v: Any) -> str:
        return _normalize_db_type(v)

    @field_validator("port", mode="before")
    @classmethod
    def _norm_port(cls, v: Any) -> Any:
        if v is None or v == "":
            return None
        return v


class SqlQuery(BaseModel):
    sql: str
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=100, ge=10, le=1000)
    session_id: str = ""
    request_id: str = ""
    confirmed: bool = False


class ExportQuery(BaseModel):
    sql: str
    session_id: str = ""


class CancelRequest(BaseModel):
    request_id: str


# ── History ─────────────────────────────────────────────

_HISTORY_LOCK = threading.Lock()


def _default_port(db_type: str) -> int:
    if db_type == "mysql":
        return 3306
    if db_type == "postgres":
        return 5432
    return 1521


def _default_name(target: dict[str, Any]) -> str:
    if target["db_type"] in ("mysql", "postgres"):
        if target["database"]:
            return f"{target['user']}@{target['host']}/{target['database']}"
        return f"{target['user']}@{target['host']}:{target['port']}"
    return f"{target['user']}@{target['host']}/{target['sid']}"


def _normalize_entry(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Accept current and legacy history shapes (Oracle SID + MySQL/PostgreSQL database)."""
    db_type = _normalize_db_type(raw.get("db_type"))
    host = str(raw.get("host") or "").strip()
    user = str(raw.get("user") or "").strip()
    if not host or not user:
        return None
    try:
        port = int(raw.get("port") or _default_port(db_type))
    except (TypeError, ValueError):
        port = _default_port(db_type)

    if db_type in ("mysql", "postgres"):
        database = str(raw.get("database") or raw.get("sid") or "").strip()
        if db_type == "postgres" and not database:
            database = "postgres"
        target = {"db_type": db_type, "host": host, "port": port, "database": database, "sid": "", "user": user}
        name = str(raw.get("name") or "").strip() or _default_name(target)
        return {
            "db_type": db_type,
            "name": name,
            "host": host,
            "port": port,
            "database": database,
            "user": user,
            "password": raw.get("password") or "",
            "read_only": bool(raw.get("read_only", False)),
        }

    sid = str(raw.get("sid") or raw.get("service") or raw.get("database") or "").strip()
    if not sid:
        return None
    target = {"db_type": "oracle", "host": host, "port": port, "sid": sid, "database": "", "user": user}
    name = str(raw.get("name") or "").strip() or _default_name(target)
    return {
        "db_type": "oracle",
        "name": name,
        "host": host,
        "port": port,
        "sid": sid,
        "user": user,
        "password": raw.get("password") or "",
        "read_only": bool(raw.get("read_only", False)),
    }


def load_history() -> list[dict[str, Any]]:
    if not os.path.exists(HISTORY_FILE):
        return []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return []
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, dict):
            entry = _normalize_entry(item)
            if entry:
                out.append(entry)
    return out


def write_history(history: list[dict[str, Any]]) -> None:
    # Write-then-rename so a crash mid-write never truncates the saved connections.
    tmp = HISTORY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(history, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, HISTORY_FILE)


def _target(conn: ConnInfo | dict[str, Any]) -> dict[str, Any]:
    get = conn.get if isinstance(conn, dict) else lambda k: getattr(conn, k)
    db_type = _normalize_db_type(get("db_type"))
    default_port = _default_port(db_type)
    try:
        port = int(get("port") or default_port)
    except (TypeError, ValueError):
        port = default_port
    host = str(get("host") or "").strip()
    user = str(get("user") or "").strip()
    if db_type in ("mysql", "postgres"):
        database = str(get("database") or get("sid") or "").strip()
        if db_type == "postgres" and not database:
            database = "postgres"
        return {"db_type": db_type, "host": host, "port": port, "database": database, "sid": "", "user": user}
    sid = str(get("sid") or get("database") or "").strip()
    return {"db_type": "oracle", "host": host, "port": port, "sid": sid, "database": "", "user": user}


def _target_key(conn: ConnInfo | dict[str, Any]) -> tuple[Any, ...]:
    t = _target(conn)
    if t["db_type"] in ("mysql", "postgres"):
        return (t["db_type"], t["host"], t["port"], t["database"], t["user"])
    return ("oracle", t["host"], t["port"], t["sid"].upper(), t["user"].upper())


def _pool_cache_key(conn: ConnInfo) -> tuple[Any, ...]:
    pwd_hash = hashlib.sha256(conn.password.encode("utf-8")).hexdigest()
    return (_target_key(conn), pwd_hash)


def _fast_json_response(payload: Any) -> Response:
    """Serialize plain dict/list payloads directly in C, skipping FastAPI's jsonable_encoder."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Response(content=body, media_type="application/json")


def _same_target(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return _target_key(a) == _target_key(b)


def saved_password(conn: ConnInfo) -> str:
    target = _target(conn)
    for h in load_history():
        if _same_target(h, target) and h.get("password"):
            return h["password"]
    return ""


def save_history(conn: ConnInfo) -> None:
    with _HISTORY_LOCK:
        history = load_history()
        target = _target(conn)
        custom_name = (conn.name or "").strip()
        if target["db_type"] in ("mysql", "postgres"):
            entry: dict[str, Any] = {
                "db_type": target["db_type"],
                "name": custom_name or _default_name(target),
                "host": target["host"],
                "port": target["port"],
                "database": target["database"],
                "user": target["user"],
                "password": conn.password,
                "read_only": bool(conn.read_only),
            }
        else:
            entry = {
                "db_type": "oracle",
                "name": custom_name or _default_name(target),
                "host": target["host"],
                "port": target["port"],
                "sid": target["sid"],
                "user": target["user"],
                "password": conn.password,
                "read_only": bool(conn.read_only),
            }

        # Reconnect without typing a name: keep the previous custom name for same target.
        if not custom_name:
            for h in history:
                if _same_target(h, entry) and h.get("name"):
                    entry["name"] = h["name"]
                    break

        # Never wipe an unrelated saved connection just because the form still held its old name.
        other_names = {h.get("name") for h in history if not _same_target(h, entry)}
        if entry["name"] in other_names:
            base = entry["name"]
            suffix = {"mysql": "MySQL", "postgres": "PG"}.get(target["db_type"], "Oracle")
            candidate = f"{base} ({suffix})"
            n = 2
            while candidate in other_names:
                candidate = f"{base} ({n})"
                n += 1
            entry["name"] = candidate

        history = [h for h in history if not _same_target(h, entry)]
        history.insert(0, entry)
        write_history(history[:HISTORY_LIMIT])


# ── DB helpers / pool ───────────────────────────────────


def _close_mysql_quietly(db: Any) -> None:
    """Close a PyMySQL connection without draining unread streaming rows."""
    try:
        res = getattr(db, "_result", None)
        if res is not None:
            res.unbuffered_active = False
            db._result = None
    except Exception:  # noqa: BLE001
        pass
    try:
        db.close()
    except Exception:  # noqa: BLE001
        pass


def _detach_mysql_stream(cur: Any, db: Any) -> None:
    """Detach an unfinished SSCursor so closing/GC won't try to drain remaining rows."""
    try:
        res = getattr(cur, "_result", None)
        if res is not None:
            res.unbuffered_active = False
        cur.connection = None
        if getattr(db, "_result", None) is res:
            db._result = None
    except Exception:  # noqa: BLE001
        pass


def open_mysql_connection(conn: ConnInfo):
    if pymysql is None:
        raise ToolError(
            "未安装 PyMySQL 驱动，请先运行：python -m pip install -r requirements.txt",
            code="driver_missing",
        )
    return pymysql.connect(
        host=conn.host.strip(),
        port=int(conn.port or 3306),
        user=conn.user.strip(),
        password=conn.password,
        database=conn.database.strip() or None,
        charset="utf8mb4",
        connect_timeout=CONNECT_TIMEOUT_S,
        autocommit=False,
    )


def _kill_mysql_thread(conn_info: ConnInfo, thread_id: int) -> bool:
    """Send KILL QUERY <thread_id> via a short-lived control connection."""
    ctrl = None
    try:
        ctrl = open_mysql_connection(conn_info)
        cur = ctrl.cursor()
        cur.execute(f"KILL QUERY {int(thread_id)}")
        cur.close()
        return True
    except Exception as exc:  # noqa: BLE001
        # 1094 = Unknown thread id (already finished).
        errno = exc.args[0] if getattr(exc, "args", None) and isinstance(exc.args[0], int) else None
        if errno == 1094:
            return False
        raise
    finally:
        if ctrl is not None:
            _close_mysql_quietly(ctrl)


class MySQLPool:
    """Small thread-safe connection pool mirroring Oracle's timed-wait pool."""

    def __init__(self, conn: ConnInfo, max_size: int = POOL_MAX, wait_timeout: float = POOL_WAIT_MS / 1000.0):
        self.conn_info = conn
        self.max_size = max_size
        self.wait_timeout = wait_timeout
        self._cond = threading.Condition()
        self._idle: list[Any] = []
        self._in_use = 0
        self._closed = False

    def acquire(self):
        deadline = time.monotonic() + self.wait_timeout
        reuse = None
        with self._cond:
            while True:
                if self._closed:
                    raise ToolError("连接已关闭，请重新连接", status=409, code="no_session")
                if self._idle:
                    reuse = self._idle.pop()
                    self._in_use += 1
                    break
                if self._in_use < self.max_size:
                    self._in_use += 1
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ToolError(
                        "连接都在忙（可能有慢查询在跑），稍后再试，或者先取消正在执行的查询",
                        code="db_error",
                    )
                self._cond.wait(timeout=remaining)

        try:
            if reuse is not None:
                try:
                    reuse.ping(reconnect=True)
                    return reuse
                except Exception:  # noqa: BLE001
                    _close_mysql_quietly(reuse)
            return open_mysql_connection(self.conn_info)
        except Exception:
            with self._cond:
                self._in_use = max(0, self._in_use - 1)
                self._cond.notify()
            raise

    def release(self, db: Any, discard: bool = False) -> None:
        if not discard and getattr(db, "open", False):
            try:
                # End any open InnoDB read-view transaction so next SELECT sees fresh data.
                db.rollback()
            except Exception:  # noqa: BLE001
                discard = True
        else:
            discard = True

        should_close = discard
        with self._cond:
            self._in_use = max(0, self._in_use - 1)
            if not discard and not self._closed:
                self._idle.append(db)
            else:
                should_close = True
            self._cond.notify()
        if should_close:
            _close_mysql_quietly(db)

    def close(self, force: bool = True) -> None:  # noqa: ARG002 — matches oracledb pool signature
        with self._cond:
            self._closed = True
            idle = self._idle[:]
            self._idle.clear()
            self._cond.notify_all()
        for db in idle:
            _close_mysql_quietly(db)


class Session:
    def __init__(self, conn: ConnInfo, pool: Any):
        self.id = uuid.uuid4().hex[:12]
        self.conn = conn
        self.db_type: str = conn.db_type
        self.pool = pool

    @property
    def name(self) -> str:
        if (self.conn.name or "").strip():
            return self.conn.name.strip()
        if self.db_type in ("mysql", "postgres"):
            return f"{self.conn.user.strip()}@{self.conn.database.strip() or self.conn.host.strip()}"
        return f"{self.conn.user.strip()}@{self.conn.sid.strip()}"

    def describe(self) -> dict[str, Any]:
        return {
            "session_id": self.id,
            "name": self.name,
            "read_only": bool(self.conn.read_only),
            **_target(self.conn),
        }


SESSION: Session | None = None
_POOL_LOCK = threading.Lock()
_POOL_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
_SCHEMA_LOCK = threading.Lock()
_SCHEMA_CACHE: OrderedDict[tuple[Any, ...], tuple[float, bytes]] = OrderedDict()

# request_id → active execution handle for /api/cancel.
# Oracle: {"db_type": "oracle", "db": conn}
# MySQL:  {"db_type": "mysql", "conn_info": ConnInfo, "thread_id": int, "cancel_event": threading.Event}
_RUNNING: dict[str, dict[str, Any]] = {}
_RUNNING_LOCK = threading.Lock()


def prepare_conn(conn: ConnInfo) -> ConnInfo:
    """Validate fields, normalize defaults, and fill in saved password when empty."""
    db_type = _normalize_db_type(conn.db_type)
    port = int(conn.port or _default_port(db_type))
    host = conn.host.strip()
    user = conn.user.strip()
    sid = (conn.sid or conn.database).strip() if db_type == "oracle" else ""
    database = (conn.database or conn.sid).strip() if db_type in ("mysql", "postgres") else ""
    if db_type == "postgres" and not database:
        database = "postgres"

    if not host:
        raise ToolError("请填写主机")
    if db_type == "oracle" and not sid:
        raise ToolError("请填写 SID")
    if not user:
        raise ToolError("请填写用户名")

    normalized = conn.model_copy(
        update={
            "db_type": db_type,
            "name": conn.name.strip(),
            "host": host,
            "port": port,
            "sid": sid,
            "database": database,
            "user": user,
        }
    )
    if normalized.password:
        return normalized
    password = saved_password(normalized)
    if not password:
        raise ToolError("请输入密码（这个连接没有保存过密码）", code="password_required")
    return normalized.model_copy(update={"password": password})


def get_dsn(conn: ConnInfo) -> str:
    """SID-only descriptor (Easy Connect /name means service name, not SID)."""
    params = oracledb.ConnectParams(
        host=conn.host.strip(),
        port=int(conn.port or 1521),
        sid=conn.sid.strip(),
        tcp_connect_timeout=CONNECT_TIMEOUT_S,
    )
    return params.get_connect_string()


def open_connection(conn: ConnInfo):
    """One-off connection (test only); session work uses the pool."""
    if conn.db_type == "mysql":
        return open_mysql_connection(conn)
    if conn.db_type == "postgres":
        return pg_backend.open_pg_connection(conn, CONNECT_TIMEOUT_S, ToolError)
    return oracledb.connect(
        user=conn.user.strip(),
        password=conn.password,
        dsn=get_dsn(conn),
    )


def _close_pool_quietly(pool: Any) -> None:
    try:
        pool.close(force=True)
    except Exception:  # noqa: BLE001
        pass


def _probe_pool(db_type: str, pool: Any) -> None:
    """Verify a pool can acquire a live connection and run SELECT 1."""
    if db_type == "mysql":
        db = None
        try:
            db = pool.acquire()
            cur = db.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            cur.close()
        except Exception:
            if db is not None:
                pool.release(db, discard=True)
            raise
        else:
            pool.release(db)
    elif db_type == "postgres":
        db = None
        try:
            db = pool.acquire()
            with db.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        except Exception:
            if db is not None:
                pool.release(db, discard=True)
            raise
        else:
            pool.release(db)
    else:
        with pool.acquire() as db:
            cur = db.cursor()
            cur.execute("SELECT 1 FROM DUAL")
            cur.fetchone()
            cur.close()


def close_pool() -> None:
    global SESSION
    pools_to_close: list[Any] = []
    seen_ids: set[int] = set()
    with _POOL_LOCK:
        old, SESSION = SESSION, None
        if old is not None and id(old.pool) not in seen_ids:
            seen_ids.add(id(old.pool))
            pools_to_close.append(old.pool)
        while _POOL_CACHE:
            _, entry = _POOL_CACHE.popitem(last=False)
            p = entry["pool"]
            if id(p) not in seen_ids:
                seen_ids.add(id(p))
                pools_to_close.append(p)
    with _SCHEMA_LOCK:
        _SCHEMA_CACHE.clear()
    for p in pools_to_close:
        _close_pool_quietly(p)


def create_session(conn: ConnInfo) -> Session:
    """Switch to a warm cached pool when available, or create a new pool and cache it."""
    global SESSION
    cache_key = _pool_cache_key(conn)
    t_key = _target_key(conn)
    now = time.monotonic()

    # Fast path: reuse a warm cached pool for this target + credentials.
    cached_pool: Any = None
    need_probe = False
    with _POOL_LOCK:
        entry = _POOL_CACHE.get(cache_key)
        if entry is not None:
            cached_pool = entry["pool"]
            need_probe = (now - entry["last_used"]) > POOL_IDLE_RECHECK_S
            _POOL_CACHE.move_to_end(cache_key)

    if cached_pool is not None:
        alive = True
        if need_probe:
            try:
                _probe_pool(conn.db_type, cached_pool)
            except Exception:  # noqa: BLE001
                alive = False
        if alive:
            session = Session(conn, cached_pool)
            with _POOL_LOCK:
                if SESSION is not None and SESSION.pool is not cached_pool:
                    for _e in _POOL_CACHE.values():
                        if _e["pool"] is SESSION.pool:
                            _e["last_used"] = time.monotonic()
                            break
                if cache_key in _POOL_CACHE:
                    _POOL_CACHE[cache_key]["last_used"] = time.monotonic()
                    _POOL_CACHE.move_to_end(cache_key)
                SESSION = session
            return session
        # Cached pool died while idle: remove and recreate below.
        with _POOL_LOCK:
            _POOL_CACHE.pop(cache_key, None)
        threading.Thread(target=_close_pool_quietly, args=(cached_pool,), daemon=True).start()

    # Cold path: open a new pool and validate connectivity.
    if conn.db_type == "mysql":
        new_pool: Any = MySQLPool(conn)
    elif conn.db_type == "postgres":
        new_pool = pg_backend.PostgresPool(
            conn,
            max_size=POOL_MAX,
            wait_timeout=POOL_WAIT_MS / 1000.0,
            connect_timeout_s=CONNECT_TIMEOUT_S,
            error_cls=ToolError,
        )
    else:
        new_pool = oracledb.create_pool(
            user=conn.user.strip(),
            password=conn.password,
            dsn=get_dsn(conn),
            min=POOL_MIN,
            max=POOL_MAX,
            increment=POOL_INCREMENT,
            ping_interval=60,
            getmode=oracledb.POOL_GETMODE_TIMEDWAIT,
            wait_timeout=POOL_WAIT_MS,
        )

    try:
        _probe_pool(conn.db_type, new_pool)
    except Exception:
        _close_pool_quietly(new_pool)
        raise

    session = Session(conn, new_pool)
    evicted: list[Any] = []
    with _POOL_LOCK:
        if SESSION is not None and SESSION.pool is not new_pool:
            for _e in _POOL_CACHE.values():
                if _e["pool"] is SESSION.pool:
                    _e["last_used"] = time.monotonic()
                    break
        # Remove any stale entry for the same target (e.g. password changed).
        stale_keys = [k for k in _POOL_CACHE if k[0] == t_key and k != cache_key]
        for sk in stale_keys:
            evicted.append(_POOL_CACHE.pop(sk)["pool"])
        _POOL_CACHE[cache_key] = {"pool": new_pool, "last_used": time.monotonic()}
        _POOL_CACHE.move_to_end(cache_key)
        while len(_POOL_CACHE) > POOL_CACHE_MAX:
            old_k, old_entry = _POOL_CACHE.popitem(last=False)
            if old_entry["pool"] is not new_pool:
                evicted.append(old_entry["pool"])
        SESSION = session

    for p in evicted:
        threading.Thread(target=_close_pool_quietly, args=(p,), daemon=True).start()
    return session


def require_session(expected_id: str = "") -> Session:
    """The page sends the session it believes it is on; refuse to run on another DB."""
    session = SESSION
    if session is None:
        raise ToolError("还没有连接数据库", status=409, code="no_session")
    if expected_id and expected_id != session.id:
        raise ToolError(
            f"当前连接已切换为「{session.name}」（可能是在其他标签页切换的），"
            "为避免在错误的库上执行，本次没有执行。确认连接后请重新执行。",
            status=409,
            code="session_changed",
            session=session.describe(),
        )
    return session


@contextmanager
def pooled_connection(session: Session) -> Iterator[Any]:
    """Acquire an Oracle connection from the session pool and return it when done."""
    with session.pool.acquire() as conn:
        yield conn


@contextmanager
def pooled_mysql_connection(session: Session) -> Iterator[tuple[Any, Callable[[], None]]]:
    """Acquire a MySQL connection with an opt-in discard callback."""
    db = session.pool.acquire()
    discard = False

    def mark_discard() -> None:
        nonlocal discard
        discard = True

    try:
        yield db, mark_discard
    except Exception:
        if not getattr(db, "open", False):
            discard = True
        raise
    finally:
        session.pool.release(db, discard=discard)


atexit.register(close_pool)


# ── SQL helpers ─────────────────────────────────────────

_LEADING_NOISE_ORACLE = re.compile(r"^(?:\s+|--[^\n]*|/\*.*?\*/)+", re.S)
_LEADING_NOISE_MYSQL = re.compile(r"^(?:\s+|(?:--|#)[^\n]*|/\*.*?\*/)+", re.S)
_DDL_KEYWORDS = {"CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE", "RENAME"}
_HIGH_RISK_DDL = {"DROP", "TRUNCATE", "GRANT", "REVOKE", "RENAME"}
_SCHEMA_CHANGE_KEYWORDS = _DDL_KEYWORDS | {"COMMENT"}
_READ_ONLY_KEYWORDS = {"SELECT", "WITH", "SHOW", "DESC", "DESCRIBE", "EXPLAIN", "VALUES", "TABLE"}
_QUERY_KEYWORDS_ORACLE = {"SELECT", "WITH"}
_QUERY_KEYWORDS_MYSQL = {"SELECT", "WITH", "SHOW", "DESC", "DESCRIBE", "EXPLAIN"}
_STRINGS_AND_COMMENTS_ORACLE = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/", re.S)
_STRINGS_AND_COMMENTS_MYSQL = re.compile(
    r"'(?:\\.|[^'\\]|'')*'|\"(?:\\.|[^\"\\]|\"\")*\"|`(?:[^`]|``)*`|(?:--|#)[^\n]*|/\*.*?\*/",
    re.S,
)


def clean_sql(sql: str) -> str:
    return sql.strip().rstrip(";").strip()


def first_keyword(sql: str, db_type: str = "oracle") -> str:
    """First keyword after leading comments / parentheses: `-- note\\n(SELECT …` → SELECT."""
    noise = _LEADING_NOISE_MYSQL if db_type == "mysql" else _LEADING_NOISE_ORACLE
    s = sql
    while True:
        stripped = noise.sub("", s).lstrip("(")
        if stripped == s:
            break
        s = stripped
    m = re.match(r"[A-Za-z]+", s)
    return m.group(0).upper() if m else ""


def missing_where(sql: str, keyword: str, db_type: str = "oracle") -> bool:
    if keyword not in ("UPDATE", "DELETE"):
        return False
    pattern = _STRINGS_AND_COMMENTS_MYSQL if db_type == "mysql" else _STRINGS_AND_COMMENTS_ORACLE
    code = pattern.sub(" ", sql)
    return re.search(r"\bWHERE\b", code, re.I) is None


def _fmt_decimal(v: Decimal) -> str:
    return format(v, "f")


def _fmt_timedelta(v: timedelta) -> str:
    total_us = int(v.total_seconds() * 1_000_000)
    sign = "-" if total_us < 0 else ""
    total_us = abs(total_us)
    total_s, us = divmod(total_us, 1_000_000)
    hours, rem = divmod(total_s, 3600)
    minutes, seconds = divmod(rem, 60)
    base = f"{sign}{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{base}.{us:06d}".rstrip("0").rstrip(".") if us else base


def _fmt_bytes(v: bytes) -> str:
    if len(v) <= 64:
        return v.hex().upper()
    return f"{v[:32].hex().upper()}…（二进制，共 {len(v)} 字节）"


def grid_cell(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        if len(v) > CELL_MAX_CHARS:
            return f"{v[:CELL_MAX_CHARS]}…（共 {len(v)} 字符，已截断，导出 CSV 可得全文）"
        return v
    if isinstance(v, Decimal):
        return _fmt_decimal(v)
    if isinstance(v, timedelta):
        return _fmt_timedelta(v)
    if isinstance(v, (dict, list)):
        s = json.dumps(v, ensure_ascii=False)
        if len(s) > CELL_MAX_CHARS:
            return f"{s[:CELL_MAX_CHARS]}…（共 {len(s)} 字符，已截断，导出 CSV 可得全文）"
        return s
    if isinstance(v, (bytes, bytearray, memoryview)):
        return _fmt_bytes(bytes(v))
    return str(v)


def export_cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, Decimal):
        return _fmt_decimal(v)
    if isinstance(v, timedelta):
        return _fmt_timedelta(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).hex().upper()
    return str(v)


_NUMERIC_TYPES = {
    "NUMBER",
    "NUMERIC",
    "BINARY_DOUBLE",
    "BINARY_FLOAT",
    "BINARY_INTEGER",
    "TINYINT",
    "SMALLINT",
    "MEDIUMINT",
    "INT",
    "INTEGER",
    "BIGINT",
    "FLOAT",
    "REAL",
    "DOUBLE",
    "DOUBLE PRECISION",
    "DECIMAL",
    "MONEY",
    "YEAR",
}


def column_type(d: Any) -> str:
    name = getattr(getattr(d, "type_code", None), "name", "") or ""
    name = name.replace("DB_TYPE_", "")
    if name == "VARCHAR":
        name = "VARCHAR2"
    elif name == "NVARCHAR":
        name = "NVARCHAR2"
    precision = getattr(d, "precision", None)
    scale = getattr(d, "scale", None)
    if name == "NUMBER" and precision:
        return f"NUMBER({precision},{scale})" if scale else f"NUMBER({precision})"
    if name in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "RAW"):
        size = getattr(d, "display_size", None) or getattr(d, "internal_size", None)
        return f"{name}({size})" if size else name
    return name


_MYSQL_TYPE_NAMES: dict[int, str] = {}
if MYSQL_FIELD_TYPE is not None:
    _MYSQL_TYPE_NAMES = {
        MYSQL_FIELD_TYPE.TINY: "TINYINT",
        MYSQL_FIELD_TYPE.SHORT: "SMALLINT",
        MYSQL_FIELD_TYPE.INT24: "MEDIUMINT",
        MYSQL_FIELD_TYPE.LONG: "INT",
        MYSQL_FIELD_TYPE.LONGLONG: "BIGINT",
        MYSQL_FIELD_TYPE.FLOAT: "FLOAT",
        MYSQL_FIELD_TYPE.DOUBLE: "DOUBLE",
        MYSQL_FIELD_TYPE.DECIMAL: "DECIMAL",
        MYSQL_FIELD_TYPE.NEWDECIMAL: "DECIMAL",
        MYSQL_FIELD_TYPE.YEAR: "YEAR",
        MYSQL_FIELD_TYPE.DATE: "DATE",
        MYSQL_FIELD_TYPE.NEWDATE: "DATE",
        MYSQL_FIELD_TYPE.TIME: "TIME",
        MYSQL_FIELD_TYPE.DATETIME: "DATETIME",
        MYSQL_FIELD_TYPE.TIMESTAMP: "TIMESTAMP",
        MYSQL_FIELD_TYPE.BIT: "BIT",
        MYSQL_FIELD_TYPE.JSON: "JSON",
        MYSQL_FIELD_TYPE.ENUM: "ENUM",
        MYSQL_FIELD_TYPE.SET: "SET",
        MYSQL_FIELD_TYPE.GEOMETRY: "GEOMETRY",
        MYSQL_FIELD_TYPE.NULL: "NULL",
    }


def mysql_column_type(field: Any, desc: Any) -> str:
    """Human-readable MySQL column type from PyMySQL field descriptor."""
    type_code = getattr(field, "type_code", None) if field is not None else desc[1]
    charsetnr = getattr(field, "charsetnr", 0) if field is not None else 0
    is_binary = charsetnr == 63

    if MYSQL_FIELD_TYPE is not None:
        if type_code in (MYSQL_FIELD_TYPE.VARCHAR, MYSQL_FIELD_TYPE.VAR_STRING):
            return "VARBINARY" if is_binary else "VARCHAR"
        if type_code == MYSQL_FIELD_TYPE.STRING:
            return "BINARY" if is_binary else "CHAR"
        if type_code == MYSQL_FIELD_TYPE.TINY_BLOB:
            return "TINYBLOB" if is_binary else "TINYTEXT"
        if type_code == MYSQL_FIELD_TYPE.MEDIUM_BLOB:
            return "MEDIUMBLOB" if is_binary else "MEDIUMTEXT"
        if type_code == MYSQL_FIELD_TYPE.LONG_BLOB:
            return "LONGBLOB" if is_binary else "LONGTEXT"
        if type_code == MYSQL_FIELD_TYPE.BLOB:
            return "BLOB" if is_binary else "TEXT"

    name = _MYSQL_TYPE_NAMES.get(type_code, "")
    if name == "DECIMAL":
        scale = getattr(field, "scale", None) if field is not None else (desc[5] if len(desc) > 5 else None)
        if scale:
            return f"DECIMAL(*,{scale})"
    return name


def is_numeric(type_label: str) -> bool:
    return type_label.split("(")[0] in _NUMERIC_TYPES


def _skip_rows(cur: Any, count: int) -> int:
    skipped = 0
    while skipped < count:
        chunk = cur.fetchmany(min(1000, count - skipped))
        if not chunk:
            break
        skipped += len(chunk)
    return skipped


def _count_rows_oracle(db: Any, sql: str) -> int | None:
    try:
        cur = db.cursor()
        cur.execute(f"SELECT COUNT(*) FROM ({sql}\n)")
        total = int(cur.fetchone()[0])
        cur.close()
        return total
    except Exception:  # noqa: BLE001 — total stays unknown, rows are still shown
        return None


def _count_rows_mysql(
    session: Session,
    db: Any | None,
    sql: str,
    request_id: str,
    cancel_event: threading.Event,
) -> int | None:
    """Count total rows for MySQL SELECT/WITH with a short timeout so huge tables never hang."""
    if cancel_event.is_set():
        raise ToolError("已取消执行", code="cancelled")

    def _run_on(conn: Any) -> int | None:
        tid = conn.thread_id()
        if request_id:
            with _RUNNING_LOCK:
                entry = _RUNNING.get(request_id)
                if entry is not None:
                    entry["thread_id"] = tid
        timed_out = threading.Event()

        def _on_timeout() -> None:
            timed_out.set()
            try:
                _kill_mysql_thread(session.conn, tid)
            except Exception:  # noqa: BLE001
                pass

        timer = threading.Timer(MYSQL_COUNT_TIMEOUT_S, _on_timeout)
        timer.daemon = True
        timer.start()
        cur = None
        try:
            cur = conn.cursor()
            cur.execute(f"SELECT COUNT(*) FROM ({sql}\n) AS _q_cnt")
            row = cur.fetchone()
            return int(row[0]) if row else None
        except Exception as exc:  # noqa: BLE001
            if cancel_event.is_set():
                raise ToolError("已取消执行", code="cancelled") from exc
            if timed_out.is_set():
                return None
            return None
        finally:
            timer.cancel()
            if cur is not None:
                try:
                    cur.close()
                except Exception:  # noqa: BLE001
                    pass

    if db is not None:
        return _run_on(db)
    with pooled_mysql_connection(session) as (fresh_db, _):
        return _run_on(fresh_db)


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


# ── Routes ──────────────────────────────────────────────


@app.get("/")
def index():
    # no-cache: after an update the browser must not keep serving the old page.
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-cache"})


@app.get("/api/status")
def status():
    session = SESSION
    return {
        "app": APP_ID,
        "version": APP_VERSION,
        "pid": os.getpid(),
        "base_dir": BASE_DIR,
        "client": "thin" if oracledb.is_thin_mode() else "thick",
        "client_error": CLIENT_ERROR,
        "mysql_available": MYSQL_ERROR == "",
        "mysql_error": MYSQL_ERROR,
        "postgres_available": PG_ERROR == "",
        "postgres_error": PG_ERROR,
        "connected": session is not None,
        **(session.describe() if session else {}),
    }


def _with_pwd_whitespace_hint(err: ToolError, conn: ConnInfo) -> ToolError:
    if conn.password and conn.password != conn.password.strip() and err.extra.get("ora") in ("MYSQL-1045", "ORA-01017", "PG-28P01", "PG-28000"):
        err.message = f"{err.message}（注意：输入的密码前后包含空格，共 {len(conn.password)} 位，请点密码框右侧眼睛检查）"
    return err


@app.post("/api/test-connection")
def test_connection(conn: ConnInfo):
    conn = prepare_conn(conn)
    try:
        db = open_connection(conn)
        try:
            cur = db.cursor()
            cur.execute("SELECT 1" if conn.db_type in ("mysql", "postgres") else "SELECT 1 FROM DUAL")
            cur.fetchone()
            cur.close()
        finally:
            db.close()
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _with_pwd_whitespace_hint(db_error(exc, conn.db_type), conn) from exc
    return {"ok": True, "message": "连接成功"}


@app.post("/api/connect")
def connect(conn: ConnInfo):
    conn = prepare_conn(conn)
    try:
        session = create_session(conn)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _with_pwd_whitespace_hint(db_error(exc, conn.db_type), conn) from exc
    save_history(conn)
    return {"ok": True, "message": "连接成功", **session.describe()}


@app.post("/api/disconnect")
def disconnect():
    close_pool()
    return {"ok": True}


@app.get("/api/connection-history")
def get_history():
    # Saved passwords stay on the server; the page only learns whether one exists.
    return [
        {**{k: v for k, v in h.items() if k != "password"}, "has_password": bool(h.get("password"))}
        for h in load_history()
    ]


@app.delete("/api/connection-history/{index}")
def delete_history(index: int, name: str = ""):
    with _HISTORY_LOCK:
        history = load_history()
        if not 0 <= index < len(history):
            raise ToolError("这条连接已经不存在，请刷新列表", status=404, code="not_found")
        if name and history[index]["name"] != name:
            raise ToolError("连接列表已变化，请刷新后再删除", status=409, code="stale")
        history.pop(index)
        write_history(history)
    return {"ok": True}


@app.get("/api/schema")
def get_schema(session_id: str = "", refresh: bool = False):
    """Tables/views + columns + comments for autocomplete (current schema/database only)."""
    session = require_session(session_id)
    t_key = _target_key(session.conn)
    now = time.monotonic()
    if not refresh:
        with _SCHEMA_LOCK:
            cached = _SCHEMA_CACHE.get(t_key)
            if cached is not None and (now - cached[0]) < SCHEMA_CACHE_TTL_S:
                _SCHEMA_CACHE.move_to_end(t_key)
                return Response(content=cached[1], media_type="application/json")
    try:
        if session.db_type == "mysql":
            data = _get_schema_mysql(session)
        elif session.db_type == "postgres":
            data = pg_backend.get_schema_postgres(session)
        else:
            data = _get_schema_oracle(session)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, session.db_type) from exc

    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with _SCHEMA_LOCK:
        _SCHEMA_CACHE[t_key] = (time.monotonic(), body)
        _SCHEMA_CACHE.move_to_end(t_key)
        while len(_SCHEMA_CACHE) > SCHEMA_CACHE_MAX:
            _SCHEMA_CACHE.popitem(last=False)
    return Response(content=body, media_type="application/json")


def _get_schema_oracle(session: Session) -> dict[str, Any]:
    with pooled_connection(session) as db:
        cur = db.cursor()
        cur.arraysize = 5000
        cur.prefetchrows = 5000

        tables: list[dict[str, str]] = []
        cur.execute(
            """
            SELECT o.OBJECT_NAME, o.OBJECT_TYPE, c.COMMENTS
            FROM USER_OBJECTS o
            LEFT JOIN USER_TAB_COMMENTS c ON c.TABLE_NAME = o.OBJECT_NAME
            WHERE o.OBJECT_TYPE IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW')
            ORDER BY o.OBJECT_TYPE, o.OBJECT_NAME
            """
        )
        seen_t: set[str] = set()
        for name, obj_type, cmt in cur:
            norm_type = "MVIEW" if obj_type == "MATERIALIZED VIEW" else obj_type
            # Materialized views also have a backing TABLE object in USER_OBJECTS; prefer MVIEW tag.
            if name in seen_t:
                if norm_type == "MVIEW":
                    for item in tables:
                        if item["name"] == name:
                            item["type"] = "MVIEW"
                            item["label"] = f"{name} [M]"
                            break
                continue
            seen_t.add(name)
            tables.append(
                {
                    "name": name,
                    "type": norm_type,
                    "comment": (cmt or "").strip(),
                    "label": f"{name} [{norm_type[:1]}]",
                }
            )

        columns: dict[str, list[str]] = {}
        col_types: dict[str, dict[str, str]] = {}
        cur.execute(
            """
            SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, DATA_LENGTH,
                   CHAR_LENGTH, CHAR_USED, DATA_PRECISION, DATA_SCALE
            FROM USER_TAB_COLUMNS
            ORDER BY TABLE_NAME, COLUMN_ID
            """
        )
        for tname, cname, dtype, dlen, clen, cused, prec, scale in cur:
            columns.setdefault(tname, []).append(cname)
            col_types.setdefault(tname, {})[cname] = _oracle_col_type(dtype, dlen, clen, cused, prec, scale)

        comments: dict[str, dict[str, str]] = {}
        cur.execute(
            """
            SELECT TABLE_NAME, COLUMN_NAME, COMMENTS
            FROM USER_COL_COMMENTS
            WHERE COMMENTS IS NOT NULL
            """
        )
        for tname, cname, cmt in cur:
            comments.setdefault(tname, {})[cname] = cmt

        col_keys: dict[str, dict[str, str]] = {}
        try:
            cur.execute(
                """
                SELECT con.TABLE_NAME, cc.COLUMN_NAME, con.CONSTRAINT_TYPE
                FROM USER_CONSTRAINTS con
                JOIN USER_CONS_COLUMNS cc ON cc.CONSTRAINT_NAME = con.CONSTRAINT_NAME
                WHERE con.CONSTRAINT_TYPE IN ('P', 'U')
                """
            )
            for tname, cname, ctype in cur:
                tmap = col_keys.setdefault(tname, {})
                if ctype == "P":
                    tmap[cname] = "PK"
                elif ctype == "U" and tmap.get(cname) != "PK":
                    tmap[cname] = "UK"
        except Exception:  # noqa: BLE001 — optional key hints
            pass

        routines: list[dict[str, Any]] = []
        try:
            cur.execute(
                """
                SELECT OBJECT_NAME, OBJECT_TYPE, STATUS
                FROM USER_OBJECTS
                WHERE OBJECT_TYPE IN ('PROCEDURE', 'FUNCTION', 'PACKAGE', 'PACKAGE BODY', 'TRIGGER')
                ORDER BY OBJECT_TYPE, OBJECT_NAME
                """
            )
            pkg_bodies: dict[str, str] = {}
            raw_routines: list[tuple[str, str, str]] = []
            for oname, otype, ostatus in cur.fetchall():
                if otype == "PACKAGE BODY":
                    pkg_bodies[oname] = str(ostatus or "VALID")
                else:
                    raw_routines.append((oname, otype, str(ostatus or "VALID")))
            for oname, otype, ostatus in raw_routines:
                has_body = otype == "PACKAGE" and oname in pkg_bodies
                status = ostatus
                if has_body and pkg_bodies[oname] != "VALID":
                    status = pkg_bodies[oname]
                routines.append(
                    {
                        "name": oname,
                        "type": otype,
                        "status": status,
                        "has_body": has_body,
                        "comment": "",
                    }
                )
        except Exception:  # noqa: BLE001
            pass

        cur.close()
        return {
            "tables": tables,
            "columns": columns,
            "comments": comments,
            "col_types": col_types,
            "col_keys": col_keys,
            "routines": routines,
        }


def _get_schema_mysql(session: Session) -> dict[str, Any]:
    if not session.conn.database.strip():
        return {"tables": [], "columns": {}, "comments": {}, "col_types": {}, "col_keys": {}, "routines": []}
    with pooled_mysql_connection(session) as (db, _):
        cur = db.cursor()

        tables: list[dict[str, str]] = []
        cur.execute(
            """
            SELECT TABLE_NAME, TABLE_TYPE, TABLE_COMMENT
            FROM INFORMATION_SCHEMA.TABLES
            WHERE TABLE_SCHEMA = DATABASE()
            ORDER BY TABLE_TYPE, TABLE_NAME
            """
        )
        for name, raw_type, cmt in cur.fetchall():
            obj_type = "VIEW" if "VIEW" in str(raw_type or "").upper() else "TABLE"
            # MySQL reports literal "VIEW" as TABLE_COMMENT for views; treat as empty.
            comment = (cmt or "").strip()
            if obj_type == "VIEW" and comment == "VIEW":
                comment = ""
            tables.append(
                {
                    "name": name,
                    "type": obj_type,
                    "comment": comment,
                    "label": f"{name} [{obj_type[:1]}]",
                }
            )

        columns: dict[str, list[str]] = {}
        comments: dict[str, dict[str, str]] = {}
        col_types: dict[str, dict[str, str]] = {}
        col_keys: dict[str, dict[str, str]] = {}
        key_map = {"PRI": "PK", "UNI": "UK", "MUL": "IDX"}
        cur.execute(
            """
            SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_KEY, COLUMN_COMMENT
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
            ORDER BY TABLE_NAME, ORDINAL_POSITION
            """
        )
        for tname, cname, ctype, ckey, cmt in cur.fetchall():
            columns.setdefault(tname, []).append(cname)
            if ctype:
                col_types.setdefault(tname, {})[cname] = ctype
            mapped_key = key_map.get(str(ckey or "").upper(), "")
            if mapped_key:
                col_keys.setdefault(tname, {})[cname] = mapped_key
            if cmt:
                comments.setdefault(tname, {})[cname] = cmt

        routines: list[dict[str, Any]] = []
        try:
            cur.execute(
                """
                SELECT ROUTINE_NAME, ROUTINE_TYPE, ROUTINE_COMMENT
                FROM INFORMATION_SCHEMA.ROUTINES
                WHERE ROUTINE_SCHEMA = DATABASE()
                ORDER BY ROUTINE_TYPE, ROUTINE_NAME
                """
            )
            for rname, rtype, rcmt in cur.fetchall():
                routines.append(
                    {
                        "name": rname,
                        "type": str(rtype or "PROCEDURE").upper(),
                        "status": "VALID",
                        "has_body": False,
                        "comment": (rcmt or "").strip(),
                    }
                )
            cur.execute(
                """
                SELECT TRIGGER_NAME, EVENT_MANIPULATION, EVENT_OBJECT_TABLE
                FROM INFORMATION_SCHEMA.TRIGGERS
                WHERE TRIGGER_SCHEMA = DATABASE()
                ORDER BY TRIGGER_NAME
                """
            )
            for tname, ev, tbl in cur.fetchall():
                routines.append(
                    {
                        "name": tname,
                        "type": "TRIGGER",
                        "status": "VALID",
                        "has_body": False,
                        "comment": f"{ev} ON {tbl}",
                    }
                )
        except Exception:  # noqa: BLE001
            pass

        cur.close()
        return {
            "tables": tables,
            "columns": columns,
            "comments": comments,
            "col_types": col_types,
            "col_keys": col_keys,
            "routines": routines,
        }


def _fmt_size(num_bytes: Any) -> str:
    if num_bytes is None:
        return ""
    try:
        n = float(num_bytes)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
    return ""


def _fmt_int(val: Any) -> str:
    if val is None:
        return ""
    try:
        return f"{int(val):,}"
    except (TypeError, ValueError):
        return str(val)


def _fmt_dt(val: Any) -> str:
    if val is None:
        return ""
    return str(val)[:19]


def _split_table_ref(raw: str) -> tuple[str, str]:
    s = (raw or "").strip()
    if not s:
        return "", ""
    parts = [p.strip().strip('`"') for p in s.split(".", 1)]
    if len(parts) == 2 and parts[0] and parts[1]:
        return parts[0], parts[1]
    return "", s.strip('`"')


def _oracle_col_type(
    data_type: str,
    data_length: Any,
    char_length: Any,
    char_used: Any,
    precision: Any,
    scale: Any,
) -> str:
    dt = (data_type or "").upper()
    if dt == "NUMBER":
        if precision is not None:
            p = int(precision)
            s = int(scale) if scale is not None else 0
            return f"NUMBER({p},{s})" if s else f"NUMBER({p})"
        if scale is not None and int(scale) == 0:
            return "INTEGER"
        return "NUMBER"
    if dt in ("VARCHAR2", "CHAR", "NVARCHAR2", "NCHAR"):
        if char_used == "C" and char_length:
            return f"{dt}({int(char_length)} CHAR)"
        size = char_length if dt in ("NVARCHAR2", "NCHAR") and char_length else data_length
        return f"{dt}({int(size)})" if size else dt
    if dt == "RAW" and data_length:
        return f"RAW({int(data_length)})"
    if dt == "FLOAT" and precision:
        return f"FLOAT({int(precision)})"
    return data_type or ""


def _quote_mysql_ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


@app.get("/api/table-detail")
def get_table_detail(table: str, session_id: str = ""):
    """Table/view metadata, columns (with full types/comments/keys), indexes, and DDL."""
    session = require_session(session_id)
    owner, tbl = _split_table_ref(table)
    if not tbl:
        raise ToolError("请指定表名")
    try:
        if session.db_type == "mysql":
            return _get_table_detail_mysql(session, owner, tbl)
        if session.db_type == "postgres":
            return pg_backend.get_table_detail_postgres(session, owner, tbl, _fmt_int, _fmt_size, ToolError)
        return _get_table_detail_oracle(session, owner, tbl)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, session.db_type) from exc


def _get_table_detail_mysql(session: Session, owner: str, tbl: str) -> dict[str, Any]:
    schema_name = owner or session.conn.database.strip()
    if not schema_name:
        raise ToolError("当前连接未指定数据库，请用 库名.表名 查看表结构")

    with pooled_mysql_connection(session) as (db, _):
        cur = db.cursor()
        cur.execute(
            """
            SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, TABLE_COMMENT, ENGINE,
                   TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, TABLE_COLLATION,
                   CREATE_TIME, UPDATE_TIME
            FROM INFORMATION_SCHEMA.TABLES
            WHERE LOWER(TABLE_SCHEMA) = LOWER(%s) AND LOWER(TABLE_NAME) = LOWER(%s)
            ORDER BY CASE WHEN TABLE_NAME = %s THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (schema_name, tbl, tbl),
        )
        trow = cur.fetchone()
        if not trow:
            cur.close()
            raise ToolError(f"找不到表或视图：{schema_name}.{tbl}", status=404, code="not_found")

        (
            exact_schema, exact_name, raw_type, raw_cmt, engine,
            table_rows, data_len, idx_len, collation, create_time, update_time,
        ) = trow
        obj_type = "VIEW" if "VIEW" in str(raw_type or "").upper() else "TABLE"
        comment = (raw_cmt or "").strip()
        if obj_type == "VIEW" and comment == "VIEW":
            comment = ""

        meta: list[dict[str, str]] = []
        if obj_type == "TABLE":
            if table_rows is not None:
                meta.append({"label": "估算行数", "value": _fmt_int(table_rows)})
            if engine:
                meta.append({"label": "存储引擎", "value": str(engine)})
            if data_len is not None:
                meta.append({"label": "数据大小", "value": _fmt_size(data_len)})
            if idx_len is not None:
                meta.append({"label": "索引大小", "value": _fmt_size(idx_len)})
            if collation:
                meta.append({"label": "排序规则", "value": str(collation)})
            if create_time:
                meta.append({"label": "创建时间", "value": _fmt_dt(create_time)})
            if update_time:
                meta.append({"label": "更新时间", "value": _fmt_dt(update_time)})

        cur.execute(
            """
            SELECT ORDINAL_POSITION, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE,
                   COLUMN_DEFAULT, COLUMN_KEY, EXTRA, COLUMN_COMMENT
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
            ORDER BY ORDINAL_POSITION
            """,
            (exact_schema, exact_name),
        )
        key_map = {"PRI": "PK", "UNI": "UK", "MUL": "IDX"}
        columns: list[dict[str, Any]] = []
        for pos, cname, ctype, is_null, default, ckey, extra, ccmt in cur.fetchall():
            columns.append(
                {
                    "pos": int(pos),
                    "name": cname,
                    "type": ctype or "",
                    "nullable": str(is_null or "").upper() == "YES",
                    "default": None if default is None else str(default),
                    "key": key_map.get(str(ckey or "").upper(), ""),
                    "extra": (extra or "").strip(),
                    "comment": (ccmt or "").strip(),
                }
            )

        indexes: list[dict[str, Any]] = []
        if obj_type == "TABLE":
            cur.execute(
                """
                SELECT INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, SUB_PART,
                       COLLATION, INDEX_TYPE, INDEX_COMMENT, CARDINALITY
                FROM INFORMATION_SCHEMA.STATISTICS
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
                ORDER BY INDEX_NAME, SEQ_IN_INDEX
                """,
                (exact_schema, exact_name),
            )
            idx_groups: dict[str, dict[str, Any]] = {}
            for iname, non_uniq, _seq, cname, sub_part, col_order, itype, icmt, card in cur.fetchall():
                col_expr = cname or ""
                if sub_part:
                    col_expr = f"{col_expr}({int(sub_part)})"
                if str(col_order or "").upper() == "D":
                    col_expr = f"{col_expr} DESC"
                grp = idx_groups.get(iname)
                if grp is None:
                    itype_u = str(itype or "").upper()
                    if iname == "PRIMARY":
                        kind = "PRIMARY"
                    elif itype_u in ("FULLTEXT", "SPATIAL"):
                        kind = itype_u
                    elif int(non_uniq or 0) == 0:
                        kind = "UNIQUE"
                    else:
                        kind = "INDEX"
                    grp = {
                        "name": iname,
                        "kind": kind,
                        "unique": int(non_uniq or 0) == 0,
                        "columns": [],
                        "type": itype_u or "BTREE",
                        "status": "",
                        "cardinality": None if card is None else int(card),
                        "comment": (icmt or "").strip(),
                    }
                    idx_groups[iname] = grp
                if col_expr:
                    grp["columns"].append(col_expr)
                if card is not None and (grp["cardinality"] is None or int(card) > grp["cardinality"]):
                    grp["cardinality"] = int(card)

            rank = {"PRIMARY": 0, "UNIQUE": 1, "FULLTEXT": 2, "SPATIAL": 2, "INDEX": 3}
            indexes = sorted(idx_groups.values(), key=lambda x: (rank.get(x["kind"], 9), x["name"]))

        ddl = ""
        ddl_error = ""
        try:
            fq = f"{_quote_mysql_ident(exact_schema)}.{_quote_mysql_ident(exact_name)}"
            cur.execute(f"SHOW CREATE TABLE {fq}")
            drow = cur.fetchone()
            if drow and len(drow) >= 2 and drow[1]:
                ddl = str(drow[1])
        except Exception as exc:  # noqa: BLE001 — privilege may block DDL; still show structure
            ddl_error = str(exc).splitlines()[0]

        cur.close()
        return {
            "db_type": "mysql",
            "schema": exact_schema,
            "name": exact_name,
            "type": obj_type,
            "comment": comment,
            "meta": meta,
            "columns": columns,
            "indexes": indexes,
            "ddl": ddl,
            "ddl_error": ddl_error,
        }


def _get_table_detail_oracle(session: Session, owner: str, tbl: str) -> dict[str, Any]:
    cur_user = session.conn.user.strip().upper()
    target_owner = owner.upper() if owner else cur_user
    use_all = bool(owner) and target_owner != cur_user

    with pooled_connection(session) as db:
        cur = db.cursor()
        if use_all:
            cur.execute(
                """
                SELECT OWNER, OBJECT_NAME, OBJECT_TYPE, STATUS
                FROM ALL_OBJECTS
                WHERE OWNER = :o AND OBJECT_TYPE IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW')
                  AND (OBJECT_NAME = :exact OR OBJECT_NAME = :upper)
                ORDER BY CASE WHEN OBJECT_NAME = :exact THEN 0 ELSE 1 END,
                         CASE WHEN OBJECT_TYPE = 'MATERIALIZED VIEW' THEN 0 ELSE 1 END
                """,
                {"o": target_owner, "exact": tbl, "upper": tbl.upper()},
            )
        else:
            cur.execute(
                """
                SELECT USER, OBJECT_NAME, OBJECT_TYPE, STATUS
                FROM USER_OBJECTS
                WHERE OBJECT_TYPE IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW')
                  AND (OBJECT_NAME = :exact OR OBJECT_NAME = :upper)
                ORDER BY CASE WHEN OBJECT_NAME = :exact THEN 0 ELSE 1 END,
                         CASE WHEN OBJECT_TYPE = 'MATERIALIZED VIEW' THEN 0 ELSE 1 END
                """,
                {"exact": tbl, "upper": tbl.upper()},
            )
        orow = cur.fetchone()
        if not orow:
            cur.close()
            label = f"{target_owner}.{tbl}" if use_all else tbl
            raise ToolError(f"找不到表或视图：{label}", status=404, code="not_found")

        exact_owner, exact_name, raw_obj_type, obj_status = orow
        ddl_obj_type = "MATERIALIZED_VIEW" if raw_obj_type == "MATERIALIZED VIEW" else raw_obj_type
        obj_type = "MVIEW" if raw_obj_type == "MATERIALIZED VIEW" else raw_obj_type
        comment = ""
        meta: list[dict[str, str]] = []

        if use_all:
            cur.execute(
                "SELECT COMMENTS FROM ALL_TAB_COMMENTS WHERE OWNER = :o AND TABLE_NAME = :t",
                {"o": exact_owner, "t": exact_name},
            )
        else:
            cur.execute(
                "SELECT COMMENTS FROM USER_TAB_COMMENTS WHERE TABLE_NAME = :t",
                {"t": exact_name},
            )
        crow = cur.fetchone()
        if crow and crow[0]:
            comment = str(crow[0]).strip()

        if obj_type == "TABLE":
            if use_all:
                cur.execute(
                    """
                    SELECT TABLESPACE_NAME, NUM_ROWS, LAST_ANALYZED, PARTITIONED
                    FROM ALL_TABLES
                    WHERE OWNER = :o AND TABLE_NAME = :t
                    """,
                    {"o": exact_owner, "t": exact_name},
                )
            else:
                cur.execute(
                    """
                    SELECT TABLESPACE_NAME, NUM_ROWS, LAST_ANALYZED, PARTITIONED
                    FROM USER_TABLES
                    WHERE TABLE_NAME = :t
                    """,
                    {"t": exact_name},
                )
            tmeta = cur.fetchone()
            if tmeta:
                tbs, num_rows, last_analyzed, partitioned = tmeta
                if num_rows is not None:
                    meta.append({"label": "估算行数", "value": _fmt_int(num_rows)})
                if tbs:
                    meta.append({"label": "表空间", "value": str(tbs)})
                if partitioned == "YES":
                    meta.append({"label": "分区表", "value": "是"})
                if last_analyzed:
                    meta.append({"label": "统计时间", "value": _fmt_dt(last_analyzed)})
        if obj_status and obj_status != "VALID":
            meta.append({"label": "状态", "value": str(obj_status)})

        # Primary / unique constraints (for PK/UK column badges & PRIMARY index tagging)
        pk_cols: set[str] = set()
        uk_cols: set[str] = set()
        pk_index_names: set[str] = set()
        if obj_type == "TABLE":
            if use_all:
                cur.execute(
                    """
                    SELECT cc.COLUMN_NAME, con.CONSTRAINT_TYPE, con.INDEX_NAME
                    FROM ALL_CONSTRAINTS con
                    JOIN ALL_CONS_COLUMNS cc
                      ON cc.OWNER = con.OWNER AND cc.CONSTRAINT_NAME = con.CONSTRAINT_NAME
                    WHERE con.OWNER = :o AND con.TABLE_NAME = :t
                      AND con.CONSTRAINT_TYPE IN ('P', 'U')
                    """,
                    {"o": exact_owner, "t": exact_name},
                )
            else:
                cur.execute(
                    """
                    SELECT cc.COLUMN_NAME, con.CONSTRAINT_TYPE, con.INDEX_NAME
                    FROM USER_CONSTRAINTS con
                    JOIN USER_CONS_COLUMNS cc ON cc.CONSTRAINT_NAME = con.CONSTRAINT_NAME
                    WHERE con.TABLE_NAME = :t AND con.CONSTRAINT_TYPE IN ('P', 'U')
                    """,
                    {"t": exact_name},
                )
            for cname, ctype, idx_name in cur.fetchall():
                if ctype == "P":
                    pk_cols.add(cname)
                    if idx_name:
                        pk_index_names.add(idx_name)
                elif ctype == "U":
                    uk_cols.add(cname)

        # Indexes
        idx_cols: set[str] = set()
        indexes: list[dict[str, Any]] = []
        if obj_type == "TABLE":
            if use_all:
                cur.execute(
                    """
                    SELECT i.INDEX_NAME, i.UNIQUENESS, i.INDEX_TYPE, i.STATUS, i.TABLESPACE_NAME,
                           ic.COLUMN_POSITION, ic.COLUMN_NAME, ic.DESCEND, ie.COLUMN_EXPRESSION
                    FROM ALL_INDEXES i
                    JOIN ALL_IND_COLUMNS ic
                      ON ic.INDEX_OWNER = i.OWNER AND ic.INDEX_NAME = i.INDEX_NAME
                    LEFT JOIN ALL_IND_EXPRESSIONS ie
                      ON ie.INDEX_OWNER = ic.INDEX_OWNER AND ie.INDEX_NAME = ic.INDEX_NAME
                     AND ie.COLUMN_POSITION = ic.COLUMN_POSITION
                    WHERE i.TABLE_OWNER = :o AND i.TABLE_NAME = :t
                    ORDER BY i.INDEX_NAME, ic.COLUMN_POSITION
                    """,
                    {"o": exact_owner, "t": exact_name},
                )
            else:
                cur.execute(
                    """
                    SELECT i.INDEX_NAME, i.UNIQUENESS, i.INDEX_TYPE, i.STATUS, i.TABLESPACE_NAME,
                           ic.COLUMN_POSITION, ic.COLUMN_NAME, ic.DESCEND, ie.COLUMN_EXPRESSION
                    FROM USER_INDEXES i
                    JOIN USER_IND_COLUMNS ic ON ic.INDEX_NAME = i.INDEX_NAME
                    LEFT JOIN USER_IND_EXPRESSIONS ie
                      ON ie.INDEX_NAME = ic.INDEX_NAME AND ie.COLUMN_POSITION = ic.COLUMN_POSITION
                    WHERE i.TABLE_NAME = :t
                    ORDER BY i.INDEX_NAME, ic.COLUMN_POSITION
                    """,
                    {"t": exact_name},
                )
            idx_groups: dict[str, dict[str, Any]] = {}
            for iname, uniq, itype, istatus, itbs, _pos, cname, descend, expr in cur.fetchall():
                is_uniq = str(uniq or "").upper() == "UNIQUE"
                if expr is not None and str(expr).strip():
                    col_expr = str(expr).strip()
                else:
                    col_expr = cname or ""
                    if is_uniq:
                        uk_cols.add(col_expr)
                    else:
                        idx_cols.add(col_expr)
                if str(descend or "").upper() == "DESC":
                    col_expr = f"{col_expr} DESC"

                grp = idx_groups.get(iname)
                if grp is None:
                    if iname in pk_index_names:
                        kind = "PRIMARY"
                    elif is_uniq:
                        kind = "UNIQUE"
                    elif "BITMAP" in str(itype or "").upper():
                        kind = "BITMAP"
                    else:
                        kind = "INDEX"
                    grp = {
                        "name": iname,
                        "kind": kind,
                        "unique": is_uniq,
                        "columns": [],
                        "type": str(itype or "NORMAL"),
                        "status": str(istatus or ""),
                        "cardinality": None,
                        "comment": f"表空间: {itbs}" if itbs else "",
                    }
                    idx_groups[iname] = grp
                if col_expr:
                    grp["columns"].append(col_expr)

            rank = {"PRIMARY": 0, "UNIQUE": 1, "BITMAP": 2, "INDEX": 3}
            indexes = sorted(idx_groups.values(), key=lambda x: (rank.get(x["kind"], 9), x["name"]))

        # Columns
        if use_all:
            cur.execute(
                """
                SELECT c.COLUMN_ID, c.COLUMN_NAME, c.DATA_TYPE, c.DATA_LENGTH,
                       c.CHAR_LENGTH, c.CHAR_USED, c.DATA_PRECISION, c.DATA_SCALE,
                       c.NULLABLE, c.DATA_DEFAULT, cc.COMMENTS
                FROM ALL_TAB_COLUMNS c
                LEFT JOIN ALL_COL_COMMENTS cc
                  ON cc.OWNER = c.OWNER AND cc.TABLE_NAME = c.TABLE_NAME AND cc.COLUMN_NAME = c.COLUMN_NAME
                WHERE c.OWNER = :o AND c.TABLE_NAME = :t
                ORDER BY c.COLUMN_ID
                """,
                {"o": exact_owner, "t": exact_name},
            )
        else:
            cur.execute(
                """
                SELECT c.COLUMN_ID, c.COLUMN_NAME, c.DATA_TYPE, c.DATA_LENGTH,
                       c.CHAR_LENGTH, c.CHAR_USED, c.DATA_PRECISION, c.DATA_SCALE,
                       c.NULLABLE, c.DATA_DEFAULT, cc.COMMENTS
                FROM USER_TAB_COLUMNS c
                LEFT JOIN USER_COL_COMMENTS cc
                  ON cc.TABLE_NAME = c.TABLE_NAME AND cc.COLUMN_NAME = c.COLUMN_NAME
                WHERE c.TABLE_NAME = :t
                ORDER BY c.COLUMN_ID
                """,
                {"t": exact_name},
            )
        columns: list[dict[str, Any]] = []
        for pos, cname, dtype, dlen, clen, cused, prec, scale, nullable, ddef, ccmt in cur.fetchall():
            if cname in pk_cols:
                key = "PK"
            elif cname in uk_cols:
                key = "UK"
            elif cname in idx_cols:
                key = "IDX"
            else:
                key = ""
            columns.append(
                {
                    "pos": int(pos),
                    "name": cname,
                    "type": _oracle_col_type(dtype, dlen, clen, cused, prec, scale),
                    "nullable": str(nullable or "").upper() == "Y",
                    "default": None if ddef is None else str(ddef).strip(),
                    "key": key,
                    "extra": "",
                    "comment": (ccmt or "").strip(),
                }
            )

        ddl = ""
        ddl_error = ""
        try:
            if use_all:
                cur.execute(
                    "SELECT DBMS_METADATA.GET_DDL(:tp, :t, :o) FROM DUAL",
                    {"tp": ddl_obj_type, "t": exact_name, "o": exact_owner},
                )
            else:
                cur.execute(
                    "SELECT DBMS_METADATA.GET_DDL(:tp, :t) FROM DUAL",
                    {"tp": ddl_obj_type, "t": exact_name},
                )
            drow = cur.fetchone()
            if drow and drow[0] is not None:
                ddl = str(drow[0]).strip()
        except Exception as exc:  # noqa: BLE001 — DBMS_METADATA may be restricted
            ddl_error = str(exc).splitlines()[0]

        cur.close()
        return {
            "db_type": "oracle",
            "schema": exact_owner,
            "name": exact_name,
            "type": obj_type,
            "comment": comment,
            "meta": meta,
            "columns": columns,
            "indexes": indexes,
            "ddl": ddl,
            "ddl_error": ddl_error,
        }


@app.get("/api/object-source")
def get_object_source(name: str, obj_type: str = "", oid: str = "", session_id: str = ""):
    """Read-only source code, parameters, and compilation status/errors for procedures/functions/packages/triggers."""
    session = require_session(session_id)
    owner, obj_name = _split_table_ref(name)
    if not obj_name:
        raise ToolError("请指定对象名称")
    try:
        if session.db_type == "mysql":
            return _get_object_source_mysql(session, owner, obj_name, obj_type)
        if session.db_type == "postgres":
            return pg_backend.get_object_source_postgres(session, owner, obj_name, obj_type, oid, ToolError)
        return _get_object_source_oracle(session, owner, obj_name, obj_type)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, session.db_type) from exc


def _get_object_source_oracle(session: Session, owner: str, obj_name: str, obj_type: str) -> dict[str, Any]:
    cur_user = session.conn.user.strip().upper()
    target_owner = owner.upper() if owner else cur_user
    use_all = bool(owner) and target_owner != cur_user
    want_type = (obj_type or "").strip().upper()
    allowed_types = ("PROCEDURE", "FUNCTION", "PACKAGE", "PACKAGE BODY", "TRIGGER")
    if want_type and want_type not in allowed_types:
        want_type = ""

    with pooled_connection(session) as db:
        cur = db.cursor()
        if use_all:
            sql_obj = """
                SELECT OWNER, OBJECT_NAME, OBJECT_TYPE, STATUS, CREATED, LAST_DDL_TIME
                FROM ALL_OBJECTS
                WHERE OWNER = :o
                  AND (OBJECT_NAME = :exact OR OBJECT_NAME = :upper)
                  AND OBJECT_TYPE IN ('PROCEDURE', 'FUNCTION', 'PACKAGE', 'PACKAGE BODY', 'TRIGGER')
            """
            params: dict[str, Any] = {"o": target_owner, "exact": obj_name, "upper": obj_name.upper()}
        else:
            sql_obj = """
                SELECT USER, OBJECT_NAME, OBJECT_TYPE, STATUS, CREATED, LAST_DDL_TIME
                FROM USER_OBJECTS
                WHERE (OBJECT_NAME = :exact OR OBJECT_NAME = :upper)
                  AND OBJECT_TYPE IN ('PROCEDURE', 'FUNCTION', 'PACKAGE', 'PACKAGE BODY', 'TRIGGER')
            """
            params = {"exact": obj_name, "upper": obj_name.upper()}
        if want_type:
            sql_obj += " AND OBJECT_TYPE = :tp"
            params["tp"] = want_type
        sql_obj += " ORDER BY CASE WHEN OBJECT_NAME = :exact THEN 0 ELSE 1 END, OBJECT_TYPE"
        cur.execute(sql_obj, params)
        orow = cur.fetchone()
        if not orow:
            cur.close()
            raise ToolError(f"找不到对象：{obj_name}", status=404, code="not_found")

        exact_owner, exact_name, exact_type, status, created, last_ddl = orow

        def fetch_source(t: str) -> str:
            if use_all:
                cur.execute(
                    "SELECT TEXT FROM ALL_SOURCE WHERE OWNER = :o AND NAME = :n AND TYPE = :t ORDER BY LINE",
                    {"o": exact_owner, "n": exact_name, "t": t},
                )
            else:
                cur.execute(
                    "SELECT TEXT FROM USER_SOURCE WHERE NAME = :n AND TYPE = :t ORDER BY LINE",
                    {"n": exact_name, "t": t},
                )
            lines = [str(r[0] or "") for r in cur.fetchall()]
            return "".join(lines).rstrip()

        source = fetch_source(exact_type)
        body_source = ""
        body_status = ""
        if exact_type == "PACKAGE":
            if use_all:
                cur.execute(
                    "SELECT STATUS FROM ALL_OBJECTS WHERE OWNER = :o AND OBJECT_NAME = :n AND OBJECT_TYPE = 'PACKAGE BODY'",
                    {"o": exact_owner, "n": exact_name},
                )
            else:
                cur.execute(
                    "SELECT STATUS FROM USER_OBJECTS WHERE OBJECT_NAME = :n AND OBJECT_TYPE = 'PACKAGE BODY'",
                    {"n": exact_name},
                )
            brow = cur.fetchone()
            if brow:
                body_status = str(brow[0] or "")
                body_source = fetch_source("PACKAGE BODY")

        errors: list[dict[str, Any]] = []
        try:
            err_types = ("PACKAGE", "PACKAGE BODY") if exact_type == "PACKAGE" else (exact_type,)
            if use_all:
                cur.execute(
                    """
                    SELECT TYPE, LINE, POSITION, TEXT, ATTRIBUTE
                    FROM ALL_ERRORS
                    WHERE OWNER = :o AND NAME = :n AND TYPE IN (:t1, :t2)
                    ORDER BY TYPE, SEQUENCE
                    """,
                    {"o": exact_owner, "n": exact_name, "t1": err_types[0], "t2": err_types[-1]},
                )
            else:
                cur.execute(
                    """
                    SELECT TYPE, LINE, POSITION, TEXT, ATTRIBUTE
                    FROM USER_ERRORS
                    WHERE NAME = :n AND TYPE IN (:t1, :t2)
                    ORDER BY TYPE, SEQUENCE
                    """,
                    {"n": exact_name, "t1": err_types[0], "t2": err_types[-1]},
                )
            for etype, eline, epos, etext, eattr in cur.fetchall():
                errors.append(
                    {
                        "scope": "BODY" if etype == "PACKAGE BODY" else "SPEC",
                        "line": int(eline or 0),
                        "position": int(epos or 0),
                        "text": str(etext or "").strip(),
                        "attribute": str(eattr or "ERROR"),
                    }
                )
        except Exception:  # noqa: BLE001
            pass

        arguments: list[dict[str, Any]] = []
        if exact_type in ("PROCEDURE", "FUNCTION"):
            try:
                if use_all:
                    cur.execute(
                        """
                        SELECT POSITION, ARGUMENT_NAME, IN_OUT, DATA_TYPE, DEFAULTED
                        FROM ALL_ARGUMENTS
                        WHERE OWNER = :o AND OBJECT_NAME = :n AND PACKAGE_NAME IS NULL AND DATA_LEVEL = 0
                        ORDER BY POSITION
                        """,
                        {"o": exact_owner, "n": exact_name},
                    )
                else:
                    cur.execute(
                        """
                        SELECT POSITION, ARGUMENT_NAME, IN_OUT, DATA_TYPE, DEFAULTED
                        FROM USER_ARGUMENTS
                        WHERE OBJECT_NAME = :n AND PACKAGE_NAME IS NULL AND DATA_LEVEL = 0
                        ORDER BY POSITION
                        """,
                        {"n": exact_name},
                    )
                for pos, aname, inout, dtype, defaulted in cur.fetchall():
                    if aname is None and pos == 0 and dtype:
                        arguments.append(
                            {
                                "pos": 0,
                                "name": "(返回值)",
                                "in_out": "RETURN",
                                "type": str(dtype),
                                "defaulted": False,
                            }
                        )
                    elif aname:
                        arguments.append(
                            {
                                "pos": int(pos or 0),
                                "name": str(aname),
                                "in_out": str(inout or "IN"),
                                "type": str(dtype or ""),
                                "defaulted": str(defaulted or "").upper() == "Y",
                            }
                        )
            except Exception:  # noqa: BLE001
                pass

        cur.close()
        overall_status = status
        if exact_type == "PACKAGE" and body_status and body_status != "VALID":
            overall_status = body_status
        meta = [{"label": "状态", "value": str(overall_status or "VALID")}]
        if created:
            meta.append({"label": "创建时间", "value": _fmt_dt(created)})
        if last_ddl:
            meta.append({"label": "最后修改", "value": _fmt_dt(last_ddl)})
        meta.append({"label": "源码行数", "value": str(len(source.splitlines()))})
        if body_source:
            meta.append({"label": "包体行数", "value": str(len(body_source.splitlines()))})

        return {
            "db_type": "oracle",
            "schema": exact_owner,
            "name": exact_name,
            "type": exact_type,
            "status": str(overall_status or "VALID"),
            "meta": meta,
            "source": source,
            "body_source": body_source,
            "body_status": body_status,
            "arguments": arguments,
            "errors": errors,
            "comment": "",
        }


def _get_object_source_mysql(session: Session, owner: str, obj_name: str, obj_type: str) -> dict[str, Any]:
    schema_name = owner or session.conn.database.strip()
    if not schema_name:
        raise ToolError("当前连接未指定数据库，请用 库名.对象名 查看源码")
    want_type = (obj_type or "").strip().upper()

    with pooled_mysql_connection(session) as (db, _):
        cur = db.cursor()
        if want_type == "TRIGGER":
            cur.execute(
                """
                SELECT TRIGGER_SCHEMA, TRIGGER_NAME, EVENT_MANIPULATION, EVENT_OBJECT_TABLE,
                       ACTION_TIMING, DEFINER, CREATED
                FROM INFORMATION_SCHEMA.TRIGGERS
                WHERE LOWER(TRIGGER_SCHEMA) = LOWER(%s) AND LOWER(TRIGGER_NAME) = LOWER(%s)
                LIMIT 1
                """,
                (schema_name, obj_name),
            )
            row = cur.fetchone()
            if not row:
                cur.close()
                raise ToolError(f"找不到触发器：{schema_name}.{obj_name}", status=404, code="not_found")
            exact_schema, exact_name, ev, tbl, timing, definer, created = row
            source = ""
            try:
                fq = f"{_quote_mysql_ident(exact_schema)}.{_quote_mysql_ident(exact_name)}"
                cur.execute(f"SHOW CREATE TRIGGER {fq}")
                srow = cur.fetchone()
                if srow and len(srow) >= 3 and srow[2]:
                    source = str(srow[2])
            except Exception as exc:  # noqa: BLE001
                source = f"-- 无法获取触发器定义：{str(exc).splitlines()[0]}"
            cur.close()
            meta = [
                {"label": "触发时机", "value": f"{timing} {ev}"},
                {"label": "所属表", "value": str(tbl)},
            ]
            if definer:
                meta.append({"label": "定义者", "value": str(definer)})
            if created:
                meta.append({"label": "创建时间", "value": _fmt_dt(created)})
            return {
                "db_type": "mysql",
                "schema": exact_schema,
                "name": exact_name,
                "type": "TRIGGER",
                "status": "VALID",
                "meta": meta,
                "source": source,
                "body_source": "",
                "body_status": "",
                "arguments": [],
                "errors": [],
                "comment": f"{timing} {ev} ON {tbl}",
            }

        sql_r = """
            SELECT ROUTINE_SCHEMA, ROUTINE_NAME, ROUTINE_TYPE, DTD_IDENTIFIER,
                   DEFINER, SECURITY_TYPE, CREATED, LAST_ALTERED, ROUTINE_COMMENT
            FROM INFORMATION_SCHEMA.ROUTINES
            WHERE LOWER(ROUTINE_SCHEMA) = LOWER(%s) AND LOWER(ROUTINE_NAME) = LOWER(%s)
        """
        args_r: list[Any] = [schema_name, obj_name]
        if want_type in ("PROCEDURE", "FUNCTION"):
            sql_r += " AND ROUTINE_TYPE = %s"
            args_r.append(want_type)
        sql_r += " LIMIT 1"
        cur.execute(sql_r, tuple(args_r))
        rrow = cur.fetchone()
        if not rrow:
            cur.close()
            raise ToolError(f"找不到存储过程或函数：{schema_name}.{obj_name}", status=404, code="not_found")
        exact_schema, exact_name, rtype, dtd, definer, sec_type, created, altered, cmt = rrow
        exact_type = str(rtype or "PROCEDURE").upper()

        source = ""
        try:
            fq = f"{_quote_mysql_ident(exact_schema)}.{_quote_mysql_ident(exact_name)}"
            cur.execute(f"SHOW CREATE {exact_type} {fq}")
            srow = cur.fetchone()
            if srow and len(srow) >= 3 and srow[2]:
                source = str(srow[2])
        except Exception as exc:  # noqa: BLE001
            source = f"-- 无法获取源码（可能缺少 SHOW_ROUTINE / SELECT 权限）：{str(exc).splitlines()[0]}"

        arguments: list[dict[str, Any]] = []
        try:
            cur.execute(
                """
                SELECT ORDINAL_POSITION, PARAMETER_NAME, PARAMETER_MODE, DTD_IDENTIFIER
                FROM INFORMATION_SCHEMA.PARAMETERS
                WHERE SPECIFIC_SCHEMA = %s AND SPECIFIC_NAME = %s AND ROUTINE_TYPE = %s
                ORDER BY ORDINAL_POSITION
                """,
                (exact_schema, exact_name, exact_type),
            )
            for pos, pname, pmode, pdtd in cur.fetchall():
                if pos == 0 and pname is None:
                    arguments.append({"pos": 0, "name": "(返回值)", "in_out": "RETURN", "type": str(pdtd or ""), "defaulted": False})
                else:
                    arguments.append({"pos": int(pos or 0), "name": str(pname or ""), "in_out": str(pmode or "IN"), "type": str(pdtd or ""), "defaulted": False})
        except Exception:  # noqa: BLE001
            pass

        cur.close()
        meta = []
        if dtd:
            meta.append({"label": "返回类型", "value": str(dtd)})
        if definer:
            meta.append({"label": "定义者", "value": str(definer)})
        if sec_type:
            meta.append({"label": "安全模式", "value": str(sec_type)})
        if created:
            meta.append({"label": "创建时间", "value": _fmt_dt(created)})
        if altered:
            meta.append({"label": "最后修改", "value": _fmt_dt(altered)})
        meta.append({"label": "源码行数", "value": str(len(source.splitlines()))})
        return {
            "db_type": "mysql",
            "schema": exact_schema,
            "name": exact_name,
            "type": exact_type,
            "status": "VALID",
            "meta": meta,
            "source": source,
            "body_source": "",
            "body_status": "",
            "arguments": arguments,
            "errors": [],
            "comment": (cmt or "").strip(),
        }


@app.post("/api/execute")
def execute_sql(query: SqlQuery):
    session = require_session(query.session_id)
    sql = clean_sql(query.sql)
    if not sql:
        raise ToolError("SQL 不能为空")

    keyword = first_keyword(sql, session.db_type)
    if session.conn.read_only and keyword not in _READ_ONLY_KEYWORDS:
        raise ToolError(
            f"当前连接「{session.name}」已开启只读模式，禁止执行 {keyword or '写'} 操作。",
            status=403,
            code="read_only",
        )
    if session.db_type == "mysql" and keyword == "USE":
        raise ToolError(
            "不支持执行 USE 切换数据库（连接池有多个连接会导致状态不一致）。"
            "请在左侧修改「数据库」后重新连接，或在 SQL 中直接写 库名.表名。"
        )
    if keyword in _DDL_KEYWORDS and not query.confirmed:
        if keyword in _HIGH_RISK_DDL:
            raise ToolError(
                f"⚠ 高危 DDL 操作：即将在「{session.name}」上执行 {keyword}，操作不可撤销且立即提交！确定要执行吗？",
                status=409,
                code="confirm_required",
            )
        raise ToolError(
            f"即将在「{session.name}」上执行 {keyword}（DDL 操作，会立即提交）。确定要执行吗？",
            status=409,
            code="confirm_required",
        )
    if missing_where(sql, keyword, session.db_type) and not query.confirmed:
        raise ToolError(
            f"这条 {keyword} 没有 WHERE 条件，会作用于「{session.name}」的整张表并立即提交。确定要执行吗？",
            status=409,
            code="confirm_required",
        )

    if session.db_type == "mysql":
        result = _execute_mysql(session, query, sql, keyword)
    elif session.db_type == "postgres":
        result = pg_backend.execute_postgres(
            session, query, sql, keyword, _RUNNING, _RUNNING_LOCK,
            _skip_rows, grid_cell, is_numeric, _elapsed_ms, ToolError, db_error,
        )
    else:
        result = _execute_oracle(session, query, sql, keyword)
    if result.get("schema_changed"):
        with _SCHEMA_LOCK:
            _SCHEMA_CACHE.pop(_target_key(session.conn), None)
    return _fast_json_response(result)


def _execute_oracle(session: Session, query: SqlQuery, sql: str, keyword: str = "") -> dict[str, Any]:
    page = query.page
    page_size = query.page_size
    offset = (page - 1) * page_size
    started = time.perf_counter()
    try:
        with pooled_connection(session) as db:
            if query.request_id:
                with _RUNNING_LOCK:
                    _RUNNING[query.request_id] = {"db_type": "oracle", "db": db}
            try:
                cur = db.cursor()
                used_server_paging = False
                if offset > 0 and keyword in _QUERY_KEYWORDS_ORACLE:
                    end_rn = offset + page_size + 1
                    paged_sql = (
                        f'SELECT * FROM (SELECT "_dbtool_q".*, ROWNUM AS "_DBTOOL_RN_" '
                        f'FROM ({sql}\n) "_dbtool_q" WHERE ROWNUM <= {end_rn}) '
                        f'WHERE "_DBTOOL_RN_" > {offset}'
                    )
                    cur.arraysize = page_size + 1
                    cur.prefetchrows = page_size + 1
                    try:
                        cur.execute(paged_sql)
                        used_server_paging = True
                    except Exception as exc:  # noqa: BLE001
                        # Cancelled by user → propagate; duplicate cols / FOR UPDATE etc. → fall back to client skip.
                        if "ORA-01013" in str(exc):
                            raise
                        cur.close()
                        cur = db.cursor()

                if not used_server_paging:
                    cur.arraysize = max(page_size + 1, 500)
                    cur.prefetchrows = page_size + 1
                    cur.execute(sql)

                if cur.description is None:
                    affected = cur.rowcount
                    db.commit()
                    cur.close()
                    if keyword in _SCHEMA_CHANGE_KEYWORDS:
                        msg = "备注更新成功（已提交）" if keyword == "COMMENT" else f"DDL（{keyword}）执行成功（已提交）"
                        return {
                            "kind": "ddl",
                            "columns": [],
                            "rows": [],
                            "affected": 0,
                            "schema_changed": True,
                            "elapsed_ms": _elapsed_ms(started),
                            "message": msg,
                        }
                    return {
                        "kind": "dml",
                        "columns": [],
                        "rows": [],
                        "affected": affected,
                        "elapsed_ms": _elapsed_ms(started),
                        "message": f"执行成功，影响 {affected} 行（已提交）",
                    }

                if used_server_paging:
                    desc = cur.description[:-1]
                    columns = [d[0] for d in desc]
                    types = [column_type(d) for d in desc]
                    fetched = cur.fetchmany(page_size + 1)
                    cur.close()
                    has_more = len(fetched) > page_size
                    rows = [[grid_cell(v) for v in row[:-1]] for row in fetched[:page_size]]
                    skipped = offset
                else:
                    columns = [d[0] for d in cur.description]
                    types = [column_type(d) for d in cur.description]
                    skipped = _skip_rows(cur, offset)
                    fetched = cur.fetchmany(page_size + 1)
                    cur.close()
                    has_more = len(fetched) > page_size
                    rows = [[grid_cell(v) for v in row] for row in fetched[:page_size]]

                # Fewer rows than a page → total is known without re-counting (unless page is beyond end).
                if has_more or (offset > 0 and not rows):
                    total = _count_rows_oracle(db, sql)
                else:
                    total = skipped + len(rows)
            finally:
                if query.request_id:
                    with _RUNNING_LOCK:
                        _RUNNING.pop(query.request_id, None)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, "oracle") from exc

    total_pages = (total + page_size - 1) // page_size if total is not None else None
    return {
        "kind": "query",
        "columns": columns,
        "types": types,
        "numeric": [is_numeric(t) for t in types],
        "rows": rows,
        "row_count": len(rows),
        "offset": offset,
        "has_more": has_more,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "elapsed_ms": _elapsed_ms(started),
    }


def _execute_mysql(session: Session, query: SqlQuery, sql: str, keyword: str) -> dict[str, Any]:
    page = query.page
    page_size = query.page_size
    offset = (page - 1) * page_size
    is_query_stmt = keyword in _QUERY_KEYWORDS_MYSQL
    started = time.perf_counter()
    cancel_event = threading.Event()
    need_fresh_count = False
    columns: list[str] = []
    types: list[str] = []
    rows: list[list[str | None]] = []
    has_more = False
    total: int | None = None

    try:
        with pooled_mysql_connection(session) as (db, mark_discard):
            tid = db.thread_id()
            if query.request_id:
                with _RUNNING_LOCK:
                    _RUNNING[query.request_id] = {
                        "db_type": "mysql",
                        "conn_info": session.conn,
                        "thread_id": tid,
                        "cancel_event": cancel_event,
                    }

            limit_applied = False
            cur = None
            try:
                if is_query_stmt:
                    limit_cap = offset + page_size + 1
                    setup_cur = db.cursor()
                    try:
                        setup_cur.execute(f"SET SESSION sql_select_limit = {limit_cap}")
                        limit_applied = True
                    finally:
                        setup_cur.close()
                    cur = db.cursor(pymysql.cursors.SSCursor)
                else:
                    cur = db.cursor()

                cur.execute(sql)

                if cancel_event.is_set():
                    if is_query_stmt:
                        _detach_mysql_stream(cur, db)
                        limit_applied = False
                        mark_discard()
                    raise ToolError("已取消执行", code="cancelled")

                if cur.description is None:
                    affected = cur.rowcount
                    db.commit()
                    cur.close()
                    cur = None
                    if keyword in _SCHEMA_CHANGE_KEYWORDS:
                        msg = "备注更新成功（已提交）" if keyword == "COMMENT" else f"DDL（{keyword}）执行成功（已提交）"
                        return {
                            "kind": "ddl",
                            "columns": [],
                            "rows": [],
                            "affected": 0,
                            "schema_changed": True,
                            "elapsed_ms": _elapsed_ms(started),
                            "message": msg,
                        }
                    return {
                        "kind": "dml",
                        "columns": [],
                        "rows": [],
                        "affected": affected,
                        "elapsed_ms": _elapsed_ms(started),
                        "message": f"执行成功，影响 {affected} 行（已提交）",
                    }

                fields = getattr(getattr(cur, "_result", None), "fields", None) or []
                columns = [d[0] for d in cur.description]
                types = [
                    mysql_column_type(fields[i] if i < len(fields) else None, d)
                    for i, d in enumerate(cur.description)
                ]
                skipped = _skip_rows(cur, offset)
                fetched = cur.fetchmany(page_size + 1)
                has_more = len(fetched) > page_size
                rows = [[grid_cell(v) for v in row] for row in fetched[:page_size]]

                if cancel_event.is_set():
                    if is_query_stmt:
                        _detach_mysql_stream(cur, db)
                        limit_applied = False
                        mark_discard()
                    raise ToolError("已取消执行", code="cancelled")

                # Check if SSCursor has reached EOF (clean reuse) or still has unread rows
                # (e.g. an explicit huge LIMIT that overrode sql_select_limit).
                stream_open = False
                if is_query_stmt:
                    res = getattr(cur, "_result", None)
                    if res is not None and getattr(res, "unbuffered_active", False):
                        if cur.fetchmany(1):
                            stream_open = True
                    if stream_open:
                        _detach_mysql_stream(cur, db)
                        cur = None
                        limit_applied = False
                        mark_discard()
                        try:
                            _kill_mysql_thread(session.conn, tid)
                        except Exception:  # noqa: BLE001
                            pass
                    else:
                        cur.close()
                        cur = None
                else:
                    cur.close()
                    cur = None

                if limit_applied and not stream_open:
                    reset_cur = db.cursor()
                    try:
                        reset_cur.execute("SET SESSION sql_select_limit = DEFAULT")
                        limit_applied = False
                    except Exception:  # noqa: BLE001
                        limit_applied = False
                        mark_discard()
                        stream_open = True
                    finally:
                        reset_cur.close()

                if not has_more:
                    total = skipped + len(rows)
                elif keyword in ("SELECT", "WITH"):
                    if stream_open:
                        need_fresh_count = True
                    else:
                        total = _count_rows_mysql(session, db, sql, query.request_id, cancel_event)
                else:
                    total = None
            except ToolError:
                raise
            except Exception as exc:  # noqa: BLE001
                if cur is not None and is_query_stmt:
                    res = getattr(cur, "_result", None)
                    if res is not None and getattr(res, "unbuffered_active", False):
                        _detach_mysql_stream(cur, db)
                        cur = None
                        limit_applied = False
                        mark_discard()
                if cancel_event.is_set():
                    raise ToolError("已取消执行", code="cancelled") from exc
                raise db_error(exc, "mysql") from exc
            finally:
                if cur is not None:
                    try:
                        cur.close()
                    except Exception:  # noqa: BLE001
                        mark_discard()
                if limit_applied and getattr(db, "open", False):
                    try:
                        reset_cur = db.cursor()
                        reset_cur.execute("SET SESSION sql_select_limit = DEFAULT")
                        reset_cur.close()
                    except Exception:  # noqa: BLE001
                        mark_discard()
                if not need_fresh_count and query.request_id:
                    with _RUNNING_LOCK:
                        _RUNNING.pop(query.request_id, None)

        if need_fresh_count:
            try:
                total = _count_rows_mysql(session, None, sql, query.request_id, cancel_event)
            finally:
                if query.request_id:
                    with _RUNNING_LOCK:
                        _RUNNING.pop(query.request_id, None)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        if cancel_event.is_set():
            raise ToolError("已取消执行", code="cancelled") from exc
        raise db_error(exc, "mysql") from exc

    total_pages = (total + page_size - 1) // page_size if total is not None else None
    return {
        "kind": "query",
        "columns": columns,
        "types": types,
        "numeric": [is_numeric(t) for t in types],
        "rows": rows,
        "row_count": len(rows),
        "offset": offset,
        "has_more": has_more,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "elapsed_ms": _elapsed_ms(started),
    }


@app.post("/api/cancel")
def cancel(req: CancelRequest):
    with _RUNNING_LOCK:
        entry = _RUNNING.get(req.request_id)
    if entry is None:
        return {"ok": True, "cancelled": False}
    try:
        if entry["db_type"] == "mysql":
            entry["cancel_event"].set()
            killed = _kill_mysql_thread(entry["conn_info"], entry["thread_id"])
            return {"ok": True, "cancelled": killed}
        entry["db"].cancel()
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, entry.get("db_type", "oracle")) from exc
    return {"ok": True, "cancelled": True}


@app.post("/api/export")
def export_csv(query: ExportQuery):
    """All rows of a query as CSV (UTF-8 BOM so Excel opens Chinese text correctly)."""
    session = require_session(query.session_id)
    sql = clean_sql(query.sql)
    # Never execute a write statement just to export it.
    if session.db_type == "mysql":
        allowed = _QUERY_KEYWORDS_MYSQL
        hint = "SELECT / WITH / SHOW / DESC / EXPLAIN"
    elif session.db_type == "postgres":
        allowed = pg_backend.PG_QUERY_KEYWORDS
        hint = "SELECT / WITH / SHOW / EXPLAIN / VALUES"
    else:
        allowed = _QUERY_KEYWORDS_ORACLE
        hint = "SELECT / WITH"
    keyword = first_keyword(sql, session.db_type)
    if keyword not in allowed:
        raise ToolError(f"只能导出查询语句（{hint}）的结果")

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\r\n")
    count = 0
    truncated = False
    try:
        if session.db_type == "postgres":
            count, truncated = pg_backend.export_postgres(
                session, sql, keyword, writer, export_cell, EXPORT_MAX_ROWS
            )
        elif session.db_type == "mysql":
            with pooled_mysql_connection(session) as (db, mark_discard):
                tid = db.thread_id()
                cur = db.cursor(pymysql.cursors.SSCursor)
                try:
                    cur.execute(sql)
                    writer.writerow([d[0] for d in cur.description or []])
                    while not truncated:
                        batch = cur.fetchmany(1000)
                        if not batch:
                            break
                        for row in batch:
                            if count >= EXPORT_MAX_ROWS:
                                truncated = True
                                break
                            writer.writerow([export_cell(v) for v in row])
                            count += 1
                    res = getattr(cur, "_result", None)
                    if truncated or (res is not None and getattr(res, "unbuffered_active", False)):
                        _detach_mysql_stream(cur, db)
                        mark_discard()
                        try:
                            _kill_mysql_thread(session.conn, tid)
                        except Exception:  # noqa: BLE001
                            pass
                    else:
                        cur.close()
                except Exception:
                    _detach_mysql_stream(cur, db)
                    mark_discard()
                    raise
        else:
            with pooled_connection(session) as db:
                cur = db.cursor()
                cur.arraysize = 1000
                cur.prefetchrows = 1000
                cur.execute(sql)
                writer.writerow([d[0] for d in cur.description or []])
                while not truncated:
                    batch = cur.fetchmany()
                    if not batch:
                        break
                    for row in batch:
                        if count >= EXPORT_MAX_ROWS:
                            truncated = True
                            break
                        writer.writerow([export_cell(v) for v in row])
                        count += 1
                cur.close()
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, session.db_type) from exc

    filename = time.strftime("query_%Y%m%d_%H%M%S.csv")
    return Response(
        buf.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Row-Count": str(count),
            "X-Truncated": "1" if truncated else "0",
            "Access-Control-Expose-Headers": "X-Row-Count, X-Truncated, Content-Disposition",
        },
    )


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
