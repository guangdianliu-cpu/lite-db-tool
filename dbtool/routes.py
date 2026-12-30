"""HTTP API: thin routes that validate input and dispatch to the per-database backend."""

from __future__ import annotations

import csv
import io
import json
import os
import time
from typing import Any

import oracledb
from fastapi import APIRouter
from fastapi.responses import Response

from dbtool import sessions
from dbtool.backends import mysql as mysql_backend
from dbtool.backends import oracle as oracle_backend
from dbtool.backends import postgres as pg_backend
from dbtool.config import (
    APP_ID,
    APP_VERSION,
    BASE_DIR,
    EXPORT_MAX_ROWS,
    SCHEMA_CACHE_MAX,
    SCHEMA_CACHE_TTL_S,
)
from dbtool.drivers import CLIENT_ERROR, MYSQL_ERROR, PG_ERROR
from dbtool.errors import ToolError, db_error
from dbtool.history import (
    HISTORY_LOCK,
    load_history,
    save_history,
    target_key,
    write_history,
)
from dbtool.models import (
    CancelRequest,
    ConnInfo,
    DisconnectRequest,
    ExportQuery,
    SqlQuery,
)
from dbtool.pools import kill_mysql_thread, open_connection
from dbtool.sessions import (
    RUNNING,
    RUNNING_LOCK,
    SCHEMA_CACHE,
    SCHEMA_LOCK,
    close_pool,
    close_session,
    create_session,
    prepare_conn,
    require_session,
)
from dbtool.sqlutil import (
    DDL_KEYWORDS,
    HIGH_RISK_DDL,
    QUERY_KEYWORDS_MYSQL,
    QUERY_KEYWORDS_ORACLE,
    QUERY_KEYWORDS_POSTGRES,
    READ_ONLY_KEYWORDS,
    clean_sql,
    first_keyword,
    missing_where,
    split_table_ref,
)

router = APIRouter()


def _fast_json_response(payload: Any) -> Response:
    """Serialize plain dict/list payloads directly in C, skipping FastAPI's jsonable_encoder."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return Response(content=body, media_type="application/json")


@router.get("/api/status")
def status():
    session = sessions.SESSION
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


@router.post("/api/test-connection")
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


@router.post("/api/connect")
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


@router.post("/api/disconnect")
def disconnect(req: DisconnectRequest | None = None):
    if req and req.session_id:
        close_session(req.session_id)
    else:
        close_pool()
    return {"ok": True}


@router.get("/api/connection-history")
def get_history():
    # Saved passwords stay on the server; the page only learns whether one exists.
    return [
        {**{k: v for k, v in h.items() if k != "password"}, "has_password": bool(h.get("password"))}
        for h in load_history()
    ]


@router.delete("/api/connection-history/{index}")
def delete_history(index: int, name: str = ""):
    with HISTORY_LOCK:
        history = load_history()
        if not 0 <= index < len(history):
            raise ToolError("这条连接已经不存在，请刷新列表", status=404, code="not_found")
        if name and history[index]["name"] != name:
            raise ToolError("连接列表已变化，请刷新后再删除", status=409, code="stale")
        history.pop(index)
        write_history(history)
    return {"ok": True}


@router.get("/api/schema")
def get_schema(session_id: str = "", refresh: bool = False):
    """Tables/views + columns + comments for autocomplete (current schema/database only)."""
    session = require_session(session_id)
    t_key = target_key(session.conn)
    now = time.monotonic()
    if not refresh:
        with SCHEMA_LOCK:
            cached = SCHEMA_CACHE.get(t_key)
            if cached is not None and (now - cached[0]) < SCHEMA_CACHE_TTL_S:
                SCHEMA_CACHE.move_to_end(t_key)
                return Response(content=cached[1], media_type="application/json")
    try:
        if session.db_type == "mysql":
            data = mysql_backend.get_schema(session)
        elif session.db_type == "postgres":
            data = pg_backend.get_schema(session)
        else:
            data = oracle_backend.get_schema(session)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, session.db_type) from exc

    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with SCHEMA_LOCK:
        SCHEMA_CACHE[t_key] = (time.monotonic(), body)
        SCHEMA_CACHE.move_to_end(t_key)
        while len(SCHEMA_CACHE) > SCHEMA_CACHE_MAX:
            SCHEMA_CACHE.popitem(last=False)
    return Response(content=body, media_type="application/json")


@router.get("/api/table-detail")
def get_table_detail(table: str, session_id: str = ""):
    """Table/view metadata, columns (with full types/comments/keys), indexes, and DDL."""
    session = require_session(session_id)
    owner, tbl = split_table_ref(table)
    if not tbl:
        raise ToolError("请指定表名")
    try:
        if session.db_type == "mysql":
            return mysql_backend.get_table_detail(session, owner, tbl)
        if session.db_type == "postgres":
            return pg_backend.get_table_detail(session, owner, tbl)
        return oracle_backend.get_table_detail(session, owner, tbl)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, session.db_type) from exc


@router.get("/api/object-source")
def get_object_source(name: str, obj_type: str = "", oid: str = "", session_id: str = ""):
    """Read-only source code, parameters, and compilation status/errors for procedures/functions/packages/triggers."""
    session = require_session(session_id)
    owner, obj_name = split_table_ref(name)
    if not obj_name:
        raise ToolError("请指定对象名称")
    try:
        if session.db_type == "mysql":
            return mysql_backend.get_object_source(session, owner, obj_name, obj_type)
        if session.db_type == "postgres":
            return pg_backend.get_object_source(session, owner, obj_name, obj_type, oid)
        return oracle_backend.get_object_source(session, owner, obj_name, obj_type)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, session.db_type) from exc


@router.post("/api/execute")
def execute_sql(query: SqlQuery):
    session = require_session(query.session_id)
    sql = clean_sql(query.sql)
    if not sql:
        raise ToolError("SQL 不能为空")

    keyword = first_keyword(sql, session.db_type)
    if session.conn.read_only and keyword not in READ_ONLY_KEYWORDS:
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
    if keyword in DDL_KEYWORDS and not query.confirmed:
        if keyword in HIGH_RISK_DDL:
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
        result = mysql_backend.execute(session, query, sql, keyword)
    elif session.db_type == "postgres":
        result = pg_backend.execute(session, query, sql, keyword)
    else:
        result = oracle_backend.execute(session, query, sql, keyword)
    if result.get("schema_changed"):
        with SCHEMA_LOCK:
            SCHEMA_CACHE.pop(target_key(session.conn), None)
    return _fast_json_response(result)


@router.post("/api/cancel")
def cancel(req: CancelRequest):
    with RUNNING_LOCK:
        entry = RUNNING.get(req.request_id)
    if entry is None:
        return {"ok": True, "cancelled": False}
    try:
        if entry["db_type"] == "mysql":
            entry["cancel_event"].set()
            killed = kill_mysql_thread(entry["conn_info"], entry["thread_id"])
            return {"ok": True, "cancelled": killed}
        entry["db"].cancel()
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error(exc, entry.get("db_type", "oracle")) from exc
    return {"ok": True, "cancelled": True}


@router.post("/api/export")
def export_csv(query: ExportQuery):
    """All rows of a query as CSV (UTF-8 BOM so Excel opens Chinese text correctly)."""
    session = require_session(query.session_id)
    sql = clean_sql(query.sql)
    # Never execute a write statement just to export it.
    if session.db_type == "mysql":
        allowed = QUERY_KEYWORDS_MYSQL
        hint = "SELECT / WITH / SHOW / DESC / EXPLAIN"
    elif session.db_type == "postgres":
        allowed = QUERY_KEYWORDS_POSTGRES
        hint = "SELECT / WITH / SHOW / EXPLAIN / VALUES"
    else:
        allowed = QUERY_KEYWORDS_ORACLE
        hint = "SELECT / WITH"
    keyword = first_keyword(sql, session.db_type)
    if keyword not in allowed:
        raise ToolError(f"只能导出查询语句（{hint}）的结果")

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\r\n")
    try:
        if session.db_type == "postgres":
            count, truncated = pg_backend.export(session, sql, keyword, writer, EXPORT_MAX_ROWS)
        elif session.db_type == "mysql":
            count, truncated = mysql_backend.export(session, sql, writer, EXPORT_MAX_ROWS)
        else:
            count, truncated = oracle_backend.export(session, sql, writer, EXPORT_MAX_ROWS)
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
