"""MySQL backend: schema, table detail, routine source, execute and export."""

from __future__ import annotations

import threading
import time
from typing import Any

from dbtool.config import EXPORT_MAX_ROWS, MYSQL_COUNT_TIMEOUT_S
from dbtool.drivers import MYSQL_FIELD_TYPE, pymysql
from dbtool.errors import ToolError, db_error
from dbtool.models import SqlQuery
from dbtool.pools import detach_mysql_stream, kill_mysql_thread
from dbtool.sessions import (
    RUNNING,
    RUNNING_LOCK,
    Session,
    pooled_mysql_connection,
)
from dbtool.sqlutil import (
    QUERY_KEYWORDS_MYSQL,
    SCHEMA_CHANGE_KEYWORDS,
    elapsed_ms,
    export_cell,
    fmt_dt,
    fmt_int,
    fmt_size,
    grid_cell,
    is_numeric,
    skip_rows,
)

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
            with RUNNING_LOCK:
                entry = RUNNING.get(request_id)
                if entry is not None:
                    entry["thread_id"] = tid
        timed_out = threading.Event()

        def _on_timeout() -> None:
            timed_out.set()
            try:
                kill_mysql_thread(session.conn, tid)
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


def _quote_mysql_ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def get_schema(session: Session) -> dict[str, Any]:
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


def get_table_detail(session: Session, owner: str, tbl: str) -> dict[str, Any]:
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
                meta.append({"label": "估算行数", "value": fmt_int(table_rows)})
            if engine:
                meta.append({"label": "存储引擎", "value": str(engine)})
            if data_len is not None:
                meta.append({"label": "数据大小", "value": fmt_size(data_len)})
            if idx_len is not None:
                meta.append({"label": "索引大小", "value": fmt_size(idx_len)})
            if collation:
                meta.append({"label": "排序规则", "value": str(collation)})
            if create_time:
                meta.append({"label": "创建时间", "value": fmt_dt(create_time)})
            if update_time:
                meta.append({"label": "更新时间", "value": fmt_dt(update_time)})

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


def get_object_source(session: Session, owner: str, obj_name: str, obj_type: str) -> dict[str, Any]:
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
                meta.append({"label": "创建时间", "value": fmt_dt(created)})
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
            meta.append({"label": "创建时间", "value": fmt_dt(created)})
        if altered:
            meta.append({"label": "最后修改", "value": fmt_dt(altered)})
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


def execute(session: Session, query: SqlQuery, sql: str, keyword: str) -> dict[str, Any]:
    page = query.page
    page_size = query.page_size
    offset = (page - 1) * page_size
    is_query_stmt = keyword in QUERY_KEYWORDS_MYSQL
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
                with RUNNING_LOCK:
                    RUNNING[query.request_id] = {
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
                        detach_mysql_stream(cur, db)
                        limit_applied = False
                        mark_discard()
                    raise ToolError("已取消执行", code="cancelled")

                if cur.description is None:
                    affected = cur.rowcount
                    db.commit()
                    cur.close()
                    cur = None
                    if keyword in SCHEMA_CHANGE_KEYWORDS:
                        msg = "备注更新成功（已提交）" if keyword == "COMMENT" else f"DDL（{keyword}）执行成功（已提交）"
                        return {
                            "kind": "ddl",
                            "columns": [],
                            "rows": [],
                            "affected": 0,
                            "schema_changed": True,
                            "elapsed_ms": elapsed_ms(started),
                            "message": msg,
                        }
                    return {
                        "kind": "dml",
                        "columns": [],
                        "rows": [],
                        "affected": affected,
                        "elapsed_ms": elapsed_ms(started),
                        "message": f"执行成功，影响 {affected} 行（已提交）",
                    }

                fields = getattr(getattr(cur, "_result", None), "fields", None) or []
                columns = [d[0] for d in cur.description]
                types = [
                    mysql_column_type(fields[i] if i < len(fields) else None, d)
                    for i, d in enumerate(cur.description)
                ]
                skipped = skip_rows(cur, offset)
                fetched = cur.fetchmany(page_size + 1)
                has_more = len(fetched) > page_size
                rows = [[grid_cell(v) for v in row] for row in fetched[:page_size]]

                if cancel_event.is_set():
                    if is_query_stmt:
                        detach_mysql_stream(cur, db)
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
                        detach_mysql_stream(cur, db)
                        cur = None
                        limit_applied = False
                        mark_discard()
                        try:
                            kill_mysql_thread(session.conn, tid)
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
                        detach_mysql_stream(cur, db)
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
                    with RUNNING_LOCK:
                        RUNNING.pop(query.request_id, None)

        if need_fresh_count:
            try:
                total = _count_rows_mysql(session, None, sql, query.request_id, cancel_event)
            finally:
                if query.request_id:
                    with RUNNING_LOCK:
                        RUNNING.pop(query.request_id, None)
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
        "elapsed_ms": elapsed_ms(started),
    }


def export(session: Session, sql: str, writer: Any, max_rows: int = EXPORT_MAX_ROWS) -> tuple[int, bool]:
    """Stream all rows of a query into a csv writer (server-side cursor); returns (row_count, truncated)."""
    count = 0
    truncated = False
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
                    if count >= max_rows:
                        truncated = True
                        break
                    writer.writerow([export_cell(v) for v in row])
                    count += 1
            res = getattr(cur, "_result", None)
            if truncated or (res is not None and getattr(res, "unbuffered_active", False)):
                detach_mysql_stream(cur, db)
                mark_discard()
                try:
                    kill_mysql_thread(session.conn, tid)
                except Exception:  # noqa: BLE001
                    pass
            else:
                cur.close()
        except Exception:
            detach_mysql_stream(cur, db)
            mark_discard()
            raise
    return count, truncated
