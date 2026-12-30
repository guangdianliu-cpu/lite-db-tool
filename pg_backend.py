"""PostgreSQL backend support for DB Tool (optional dependency: psycopg[binary])."""

from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator

try:
    import psycopg

    PG_ERROR = ""
except Exception as exc:  # noqa: BLE001 — Oracle & MySQL still work without psycopg
    psycopg = None  # type: ignore[assignment]
    PG_ERROR = str(exc)

PG_QUERY_KEYWORDS = {"SELECT", "WITH", "SHOW", "EXPLAIN", "VALUES", "TABLE"}
PG_STREAMABLE_KEYWORDS = {"SELECT", "WITH", "VALUES", "TABLE"}
PG_COUNT_TIMEOUT_MS = 3000

PG_ERROR_HINTS = {
    "28P01": "用户名或密码错误",
    "28000": "认证失败：检查用户名、密码或 pg_hba.conf 访问权限",
    "3D000": "数据库不存在：检查数据库名称拼写",
    "53300": "数据库连接数已满，稍后再试",
    "57014": "已取消执行",
    "42P01": "表或视图不存在：检查表名拼写、大小写，或是否需要加 schema 前缀（如 public.表名）",
    "42703": "字段名不存在：检查列名拼写，以及表别名是否写对",
    "42702": "列名不明确：多表查询时给同名列加上表别名前缀",
    "42601": "SQL 语法错误：检查关键字、逗号、引号或是否多写了分号",
    "42501": "权限不足：当前账号没有执行该操作的权限",
    "23505": "违反唯一约束：已存在相同主键 / 唯一键的数据",
    "23502": "不能插入空值：有必填字段没有给值",
    "23503": "违反外键约束：引用的父记录不存在或仍有子记录引用",
    "22001": "值太长，超出字段长度",
    "22003": "数值超出字段范围",
    "22P02": "数据格式不正确（如数字、日期或 UUID 格式不匹配）",
    "22012": "除数为零",
    "42803": "不是 GROUP BY 表达式：SELECT 里的非聚合列要写进 GROUP BY",
    "42883": "函数或操作符不存在：检查参数类型是否需要显式转换",
    "55P03": "资源正忙：数据被其他会话锁住了，稍后再试",
    "40P01": "发生死锁，请重新执行",
    "21000": "子查询返回了多行：把 = 换成 IN，或者让子查询只返回一行",
}

_PG_OID_TYPES = {
    16: "BOOL",
    17: "BYTEA",
    18: "CHAR",
    19: "NAME",
    20: "BIGINT",
    21: "SMALLINT",
    23: "INTEGER",
    25: "TEXT",
    26: "OID",
    114: "JSON",
    142: "XML",
    700: "REAL",
    701: "DOUBLE PRECISION",
    790: "MONEY",
    829: "MACADDR",
    869: "INET",
    650: "CIDR",
    1042: "CHAR",
    1043: "VARCHAR",
    1082: "DATE",
    1083: "TIME",
    1114: "TIMESTAMP",
    1184: "TIMESTAMPTZ",
    1186: "INTERVAL",
    1266: "TIMETZ",
    1560: "BIT",
    1562: "VARBIT",
    1700: "NUMERIC",
    2950: "UUID",
    3802: "JSONB",
}


def is_pg_error(exc: Exception) -> bool:
    return psycopg is not None and isinstance(exc, psycopg.Error)


def parse_pg_error(exc: Exception) -> tuple[str, str, str, str]:
    """Return (message, code, raw, db_code) for a PostgreSQL exception."""
    raw = str(exc).strip() or exc.__class__.__name__
    sqlstate = getattr(exc, "sqlstate", None) or ""
    db_code = f"PG-{sqlstate}" if sqlstate else ""
    if sqlstate == "57014":
        return "已取消执行", "cancelled", raw, db_code
    hint = PG_ERROR_HINTS.get(sqlstate, "")
    if not hint:
        low = raw.lower()
        if "timeout expired" in low or "timed out" in low:
            hint = "连接超时：检查网络 / VPN，以及主机和端口"
        elif "could not translate host name" in low or "name or service not known" in low:
            hint = "找不到主机：主机名或 IP 写错了"
        elif "connection refused" in low or "could not connect" in low:
            hint = "连不上 PostgreSQL：检查网络 / VPN，以及主机和端口"
        elif "password authentication failed" in low:
            hint = "用户名或密码错误"
        elif "does not exist" in low and "database" in low:
            hint = "数据库不存在：检查数据库名称拼写"
    first_line = raw.splitlines()[0]
    return hint or first_line, "db_error", raw, db_code


def pg_column_type(desc: Any) -> str:
    type_code = getattr(desc, "type_code", None)
    if type_code is None and isinstance(desc, (tuple, list)) and len(desc) > 1:
        type_code = desc[1]
    return _PG_OID_TYPES.get(type_code, "")


def quote_pg_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def open_pg_connection(conn: Any, connect_timeout_s: int, error_cls: type[Exception]):
    if psycopg is None:
        raise error_cls(
            '未安装 PostgreSQL 驱动（psycopg），请先运行：python -m pip install "psycopg[binary]"',
            code="driver_missing",
        )
    return psycopg.connect(
        host=conn.host.strip(),
        port=int(conn.port or 5432),
        user=conn.user.strip(),
        password=conn.password,
        dbname=conn.database.strip() or "postgres",
        connect_timeout=connect_timeout_s,
        autocommit=False,
    )


def _close_pg_quietly(db: Any) -> None:
    try:
        db.close()
    except Exception:  # noqa: BLE001
        pass


class PostgresPool:
    """Small thread-safe timed-wait connection pool for PostgreSQL."""

    def __init__(
        self,
        conn: Any,
        max_size: int,
        wait_timeout: float,
        connect_timeout_s: int,
        error_cls: type[Exception],
    ):
        self.conn_info = conn
        self.max_size = max_size
        self.wait_timeout = wait_timeout
        self.connect_timeout_s = connect_timeout_s
        self.error_cls = error_cls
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
                    raise self.error_cls("连接已关闭，请重新连接", status=409, code="no_session")
                if self._idle:
                    reuse = self._idle.pop()
                    self._in_use += 1
                    break
                if self._in_use < self.max_size:
                    self._in_use += 1
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self.error_cls(
                        "连接都在忙（可能有慢查询在跑），稍后再试，或者先取消正在执行的查询",
                        code="db_error",
                    )
                self._cond.wait(timeout=remaining)

        try:
            if reuse is not None:
                if not getattr(reuse, "closed", False):
                    try:
                        with reuse.cursor() as cur:
                            cur.execute("SELECT 1")
                            cur.fetchone()
                        reuse.rollback()
                        return reuse
                    except Exception:  # noqa: BLE001
                        _close_pg_quietly(reuse)
                else:
                    _close_pg_quietly(reuse)
            return open_pg_connection(self.conn_info, self.connect_timeout_s, self.error_cls)
        except Exception:
            with self._cond:
                self._in_use = max(0, self._in_use - 1)
                self._cond.notify()
            raise

    def release(self, db: Any, discard: bool = False) -> None:
        if not discard and not getattr(db, "closed", False):
            try:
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
            _close_pg_quietly(db)

    def close(self, force: bool = True) -> None:  # noqa: ARG002
        with self._cond:
            self._closed = True
            idle = self._idle[:]
            self._idle.clear()
            self._cond.notify_all()
        for db in idle:
            _close_pg_quietly(db)


@contextmanager
def pooled_pg_connection(session: Any) -> Iterator[tuple[Any, Callable[[], None]]]:
    db = session.pool.acquire()
    discard = False

    def mark_discard() -> None:
        nonlocal discard
        discard = True

    try:
        yield db, mark_discard
    except Exception:
        if getattr(db, "closed", False):
            discard = True
        raise
    finally:
        session.pool.release(db, discard=discard)


def get_schema_postgres(session: Any) -> dict[str, Any]:
    with pooled_pg_connection(session) as (db, _):
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT c.relname,
                       CASE WHEN c.relkind IN ('v', 'm') THEN 'VIEW' ELSE 'TABLE' END AS obj_type,
                       COALESCE(pg_catalog.obj_description(c.oid, 'pg_class'), '') AS cmt,
                       n.nspname
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND n.nspname = ANY(pg_catalog.current_schemas(false))
                  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                ORDER BY obj_type, c.relname
                """
            )
            seen_names: set[str] = set()
            tables: list[dict[str, str]] = []
            for name, obj_type, cmt, _nsp in cur.fetchall():
                if name in seen_names:
                    continue
                seen_names.add(name)
                tables.append(
                    {
                        "name": name,
                        "type": obj_type,
                        "comment": (cmt or "").strip(),
                        "label": f"{name} [{obj_type[:1]}]",
                    }
                )

            cur.execute(
                """
                SELECT c.relname,
                       a.attname,
                       pg_catalog.format_type(a.atttypid, a.atttypmod) AS col_type,
                       COALESCE(pg_catalog.col_description(c.oid, a.attnum), '') AS cmt
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
                WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND n.nspname = ANY(pg_catalog.current_schemas(false))
                  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                  AND a.attnum > 0 AND NOT a.attisdropped
                ORDER BY c.relname, a.attnum
                """
            )
            columns: dict[str, list[str]] = {}
            comments: dict[str, dict[str, str]] = {}
            col_types: dict[str, dict[str, str]] = {}
            for tname, cname, ctype, cmt in cur.fetchall():
                cols = columns.setdefault(tname, [])
                if cname not in cols:
                    cols.append(cname)
                if ctype:
                    col_types.setdefault(tname, {})[cname] = ctype
                if cmt:
                    comments.setdefault(tname, {})[cname] = cmt.strip()

            col_keys: dict[str, dict[str, str]] = {}
            try:
                cur.execute(
                    """
                    SELECT c.relname, a.attname, ix.indisprimary, ix.indisunique
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    JOIN pg_catalog.pg_index ix ON ix.indrelid = c.oid
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid = c.oid AND a.attnum = ANY(ix.indkey)
                    WHERE c.relkind IN ('r', 'p')
                      AND n.nspname = ANY(pg_catalog.current_schemas(false))
                      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                    """
                )
                for tname, cname, is_pk, is_uk in cur.fetchall():
                    tmap = col_keys.setdefault(tname, {})
                    if is_pk:
                        tmap[cname] = "PK"
                    elif is_uk and tmap.get(cname) != "PK":
                        tmap[cname] = "UK"
                    elif cname not in tmap:
                        tmap[cname] = "IDX"
            except Exception:  # noqa: BLE001
                pass

            routines: list[dict[str, Any]] = []
            try:
                cur.execute(
                    """
                    SELECT p.oid,
                           p.proname,
                           CASE p.prokind WHEN 'p' THEN 'PROCEDURE' ELSE 'FUNCTION' END AS obj_type,
                           pg_catalog.pg_get_function_identity_arguments(p.oid) AS args,
                           COALESCE(pg_catalog.obj_description(p.oid, 'pg_proc'), '') AS cmt
                    FROM pg_catalog.pg_proc p
                    JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = ANY(pg_catalog.current_schemas(false))
                      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                      AND p.prokind IN ('f', 'p')
                    ORDER BY obj_type, p.proname, p.oid
                    """
                )
                for oid, pname, otype, args, cmt in cur.fetchall():
                    sig = f"({args})" if args else "()"
                    routines.append(
                        {
                            "name": pname,
                            "type": otype,
                            "oid": str(oid),
                            "status": "VALID",
                            "has_body": False,
                            "comment": (cmt or "").strip() or sig,
                        }
                    )
                cur.execute(
                    """
                    SELECT t.oid, t.tgname, c.relname
                    FROM pg_catalog.pg_trigger t
                    JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE NOT t.tgisinternal
                      AND n.nspname = ANY(pg_catalog.current_schemas(false))
                      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                    ORDER BY t.tgname
                    """
                )
                for oid, tgname, relname in cur.fetchall():
                    routines.append(
                        {
                            "name": tgname,
                            "type": "TRIGGER",
                            "oid": str(oid),
                            "status": "VALID",
                            "has_body": False,
                            "comment": f"ON {relname}",
                        }
                    )
            except Exception:  # noqa: BLE001
                pass

        return {
            "tables": tables,
            "columns": columns,
            "comments": comments,
            "col_types": col_types,
            "col_keys": col_keys,
            "routines": routines,
        }


def get_object_source_postgres(
    session: Any,
    owner: str,
    name: str,
    obj_type: str,
    oid_str: str,
    error_cls: type[Exception],
) -> dict[str, Any]:
    otype = (obj_type or "").strip().upper()
    with pooled_pg_connection(session) as (db, _):
        with db.cursor() as cur:
            if otype == "TRIGGER":
                if oid_str and oid_str.isdigit():
                    cur.execute(
                        """
                        SELECT t.oid, n.nspname, t.tgname, c.relname, t.tgenabled,
                               pg_catalog.pg_get_triggerdef(t.oid, true)
                        FROM pg_catalog.pg_trigger t
                        JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
                        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                        WHERE t.oid = %s AND NOT t.tgisinternal
                        """,
                        (int(oid_str),),
                    )
                else:
                    cur.execute(
                        """
                        SELECT t.oid, n.nspname, t.tgname, c.relname, t.tgenabled,
                               pg_catalog.pg_get_triggerdef(t.oid, true)
                        FROM pg_catalog.pg_trigger t
                        JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
                        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                        WHERE NOT t.tgisinternal
                          AND n.nspname = ANY(pg_catalog.current_schemas(false))
                          AND LOWER(t.tgname) = LOWER(%s)
                        LIMIT 1
                        """,
                        (name,),
                    )
                row = cur.fetchone()
                if not row:
                    raise error_cls(f"找不到触发器：{name}", status=404, code="not_found")
                _oid, exact_schema, exact_name, relname, enabled, tdef = row
                status = "DISABLED" if enabled == "D" else "VALID"
                src = str(tdef or "").strip()
                return {
                    "db_type": "postgres",
                    "schema": exact_schema,
                    "name": exact_name,
                    "type": "TRIGGER",
                    "status": status,
                    "meta": [
                        {"label": "所属表", "value": relname},
                        {"label": "状态", "value": status},
                        {"label": "源码行数", "value": str(len(src.splitlines()))},
                    ],
                    "source": src,
                    "body_source": "",
                    "body_status": "",
                    "arguments": [],
                    "errors": [],
                    "comment": f"ON {relname}",
                }

            # FUNCTION / PROCEDURE
            if oid_str and oid_str.isdigit():
                cur.execute(
                    """
                    SELECT p.oid, n.nspname, p.proname, p.prokind, l.lanname,
                           pg_catalog.pg_get_function_result(p.oid),
                           pg_catalog.pg_get_function_arguments(p.oid),
                           pg_catalog.pg_get_functiondef(p.oid),
                           COALESCE(pg_catalog.obj_description(p.oid, 'pg_proc'), '')
                    FROM pg_catalog.pg_proc p
                    JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                    JOIN pg_catalog.pg_language l ON l.oid = p.prolang
                    WHERE p.oid = %s
                    """,
                    (int(oid_str),),
                )
            else:
                cur.execute(
                    """
                    SELECT p.oid, n.nspname, p.proname, p.prokind, l.lanname,
                           pg_catalog.pg_get_function_result(p.oid),
                           pg_catalog.pg_get_function_arguments(p.oid),
                           pg_catalog.pg_get_functiondef(p.oid),
                           COALESCE(pg_catalog.obj_description(p.oid, 'pg_proc'), '')
                    FROM pg_catalog.pg_proc p
                    JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                    JOIN pg_catalog.pg_language l ON l.oid = p.prolang
                    WHERE LOWER(p.proname) = LOWER(%s)
                      AND (%s = '' OR LOWER(n.nspname) = LOWER(%s))
                      AND n.nspname = ANY(pg_catalog.current_schemas(false))
                    LIMIT 1
                    """,
                    (name, owner, owner),
                )
            row = cur.fetchone()
            if not row:
                raise error_cls(f"找不到函数或存储过程：{name}", status=404, code="not_found")
            _oid, exact_schema, exact_name, prokind, lanname, ret_type, args_str, fdef, cmt = row
            kind = "PROCEDURE" if prokind == "p" else "FUNCTION"
            src = str(fdef or "").strip()
            meta = [{"label": "语言", "value": str(lanname)}]
            if ret_type:
                meta.append({"label": "返回类型", "value": str(ret_type)})
            if args_str:
                meta.append({"label": "参数签名", "value": str(args_str)})
            meta.append({"label": "源码行数", "value": str(len(src.splitlines()))})
            return {
                "db_type": "postgres",
                "schema": exact_schema,
                "name": exact_name,
                "type": kind,
                "status": "VALID",
                "meta": meta,
                "source": src,
                "body_source": "",
                "body_status": "",
                "arguments": [],
                "errors": [],
                "comment": (cmt or "").strip(),
            }


def get_table_detail_postgres(
    session: Any,
    owner: str,
    tbl: str,
    fmt_int: Callable[[Any], str],
    fmt_size: Callable[[Any], str],
    error_cls: type[Exception],
) -> dict[str, Any]:
    with pooled_pg_connection(session) as (db, _):
        with db.cursor() as cur:
            if owner:
                cur.execute(
                    """
                    SELECT c.oid, n.nspname, c.relname, c.relkind,
                           COALESCE(pg_catalog.obj_description(c.oid, 'pg_class'), ''),
                           c.reltuples
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
                      AND LOWER(n.nspname) = LOWER(%s)
                      AND LOWER(c.relname) = LOWER(%s)
                    ORDER BY CASE WHEN c.relname = %s THEN 0 ELSE 1 END
                    LIMIT 1
                    """,
                    (owner, tbl, tbl),
                )
            else:
                cur.execute(
                    """
                    SELECT c.oid, n.nspname, c.relname, c.relkind,
                           COALESCE(pg_catalog.obj_description(c.oid, 'pg_class'), ''),
                           c.reltuples
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
                      AND n.nspname = ANY(pg_catalog.current_schemas(false))
                      AND LOWER(c.relname) = LOWER(%s)
                    ORDER BY CASE WHEN c.relname = %s THEN 0 ELSE 1 END,
                             array_position(pg_catalog.current_schemas(false), n.nspname)
                    LIMIT 1
                    """,
                    (tbl, tbl),
                )
            row = cur.fetchone()
            if not row:
                label = f"{owner}.{tbl}" if owner else tbl
                raise error_cls(f"找不到表或视图：{label}", status=404, code="not_found")

            oid, exact_schema, exact_name, relkind, raw_cmt, reltuples = row
            obj_type = "VIEW" if relkind in ("v", "m") else "TABLE"
            comment = (raw_cmt or "").strip()

            kind_label = {
                "r": "普通表",
                "p": "分区表",
                "v": "视图",
                "m": "物化视图",
                "f": "外部表",
            }.get(relkind, "")

            meta: list[dict[str, str]] = []
            if kind_label and relkind != "r":
                meta.append({"label": "对象类型", "value": kind_label})
            if obj_type == "TABLE":
                if reltuples is not None and float(reltuples) >= 0:
                    meta.append({"label": "估算行数", "value": fmt_int(int(reltuples))})
                try:
                    cur.execute(
                        """
                        SELECT pg_catalog.pg_table_size(%s),
                               pg_catalog.pg_indexes_size(%s),
                               pg_catalog.pg_total_relation_size(%s)
                        """,
                        (oid, oid, oid),
                    )
                    srow = cur.fetchone()
                    if srow:
                        if srow[0] is not None:
                            meta.append({"label": "数据大小", "value": fmt_size(srow[0])})
                        if srow[1] is not None:
                            meta.append({"label": "索引大小", "value": fmt_size(srow[1])})
                        if srow[2] is not None:
                            meta.append({"label": "总占用", "value": fmt_size(srow[2])})
                except Exception:  # noqa: BLE001
                    pass

            # Indexes
            pk_cols: set[str] = set()
            uk_cols: set[str] = set()
            idx_cols: set[str] = set()
            indexes: list[dict[str, Any]] = []
            index_defs: list[str] = []

            if relkind in ("r", "p", "m"):
                cur.execute(
                    """
                    SELECT i.relname AS index_name,
                           ix.indisprimary,
                           ix.indisunique,
                           ix.indisvalid,
                           am.amname AS index_type,
                           pg_catalog.pg_get_indexdef(i.oid) AS index_def,
                           COALESCE(pg_catalog.obj_description(i.oid, 'pg_class'), '') AS idx_cmt,
                           ARRAY(
                               SELECT pg_catalog.pg_get_indexdef(ix.indexrelid, k, true)
                               FROM generate_series(1, ix.indnkeyatts) AS k
                           ) AS key_cols,
                           ARRAY(
                               SELECT a.attname
                               FROM pg_catalog.pg_attribute a
                               WHERE a.attrelid = ix.indrelid AND a.attnum = ANY(ix.indkey)
                           ) AS raw_cols
                    FROM pg_catalog.pg_index ix
                    JOIN pg_catalog.pg_class i ON i.oid = ix.indexrelid
                    JOIN pg_catalog.pg_am am ON am.oid = i.relam
                    WHERE ix.indrelid = %s
                    ORDER BY ix.indisprimary DESC, ix.indisunique DESC, i.relname
                    """,
                    (oid,),
                )
                for iname, is_pk, is_uk, is_valid, itype, idef, icmt, kcols, rcols in cur.fetchall():
                    for rc in rcols or []:
                        if is_pk:
                            pk_cols.add(rc)
                        elif is_uk:
                            uk_cols.add(rc)
                        else:
                            idx_cols.add(rc)
                    kind = "PRIMARY" if is_pk else ("UNIQUE" if is_uk else "INDEX")
                    indexes.append(
                        {
                            "name": iname,
                            "kind": kind,
                            "unique": bool(is_pk or is_uk),
                            "columns": list(kcols or []),
                            "type": str(itype or "btree").upper(),
                            "status": "VALID" if is_valid else "INVALID",
                            "cardinality": None,
                            "comment": (icmt or "").strip(),
                        }
                    )
                    if idef and not is_pk:
                        index_defs.append(str(idef).rstrip(";") + ";")

            # Columns
            cur.execute(
                """
                SELECT a.attnum,
                       a.attname,
                       pg_catalog.format_type(a.atttypid, a.atttypmod) AS col_type,
                       NOT a.attnotnull AS is_nullable,
                       pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS col_default,
                       COALESCE(pg_catalog.col_description(a.attrelid, a.attnum), '') AS cmt
                FROM pg_catalog.pg_attribute a
                LEFT JOIN pg_catalog.pg_attrdef ad
                  ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
                WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
                ORDER BY a.attnum
                """,
                (oid,),
            )
            columns: list[dict[str, Any]] = []
            for pos, cname, ctype, is_null, ddef, ccmt in cur.fetchall():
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
                        "type": ctype or "",
                        "nullable": bool(is_null),
                        "default": None if ddef is None else str(ddef),
                        "key": key,
                        "extra": "",
                        "comment": (ccmt or "").strip(),
                    }
                )

            # Synthesize DDL cleanly (works without pg_dump binary)
            ddl = ""
            ddl_error = ""
            try:
                fq = f"{quote_pg_ident(exact_schema)}.{quote_pg_ident(exact_name)}"
                if relkind in ("v", "m"):
                    cur.execute("SELECT pg_catalog.pg_get_viewdef(%s, true)", (oid,))
                    vrow = cur.fetchone()
                    prefix = "CREATE MATERIALIZED VIEW" if relkind == "m" else "CREATE OR REPLACE VIEW"
                    if vrow and vrow[0]:
                        ddl = f"{prefix} {fq} AS\n{str(vrow[0]).strip()}"
                else:
                    col_lines = []
                    for c in columns:
                        line = f"  {quote_pg_ident(c['name'])} {c['type']}"
                        if not c["nullable"]:
                            line += " NOT NULL"
                        if c["default"] is not None:
                            line += f" DEFAULT {c['default']}"
                        col_lines.append(line)
                    pk_idx = next((idx for idx in indexes if idx["kind"] == "PRIMARY"), None)
                    if pk_idx and pk_idx["columns"]:
                        col_lines.append(
                            f"  CONSTRAINT {quote_pg_ident(pk_idx['name'])} PRIMARY KEY ({', '.join(pk_idx['columns'])})"
                        )
                    parts = [f"CREATE TABLE {fq} (\n" + ",\n".join(col_lines) + "\n);"]
                    if comment:
                        escaped_cmt = comment.replace("'", "''")
                        parts.append(f"COMMENT ON TABLE {fq} IS '{escaped_cmt}';")
                    for c in columns:
                        if c["comment"]:
                            ec = c["comment"].replace("'", "''")
                            parts.append(f"COMMENT ON COLUMN {fq}.{quote_pg_ident(c['name'])} IS '{ec}';")
                    parts.extend(index_defs)
                    ddl = "\n\n".join(parts)
            except Exception as exc:  # noqa: BLE001
                ddl_error = str(exc).splitlines()[0]

        return {
            "db_type": "postgres",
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


def _count_rows_pg(db: Any, sql: str) -> int | None:
    """Count total rows with a 3s statement_timeout inside a savepoint so huge queries never hang."""
    try:
        with db.cursor() as cur:
            cur.execute("SAVEPOINT _dbtool_cnt")
            try:
                cur.execute(f"SET LOCAL statement_timeout = {PG_COUNT_TIMEOUT_MS}")
                cur.execute(f"SELECT COUNT(*) FROM ({sql}\n) AS _q_cnt")
                row = cur.fetchone()
                cur.execute("RELEASE SAVEPOINT _dbtool_cnt")
                return int(row[0]) if row else None
            except Exception:  # noqa: BLE001
                cur.execute("ROLLBACK TO SAVEPOINT _dbtool_cnt")
                cur.execute("RELEASE SAVEPOINT _dbtool_cnt")
                return None
    except Exception:  # noqa: BLE001
        return None


def execute_postgres(
    session: Any,
    query: Any,
    sql: str,
    keyword: str,
    running_map: dict[str, dict[str, Any]],
    running_lock: threading.Lock,
    skip_rows: Callable[[Any, int], int],
    grid_cell: Callable[[Any], str | None],
    is_numeric: Callable[[str], bool],
    elapsed_ms: Callable[[float], int],
    error_cls: type[Exception],
    db_error_fn: Callable[[Exception, str], Exception],
) -> dict[str, Any]:
    page = query.page
    page_size = query.page_size
    offset = (page - 1) * page_size
    started = time.perf_counter()
    streamable = keyword in PG_STREAMABLE_KEYWORDS

    try:
        with pooled_pg_connection(session) as (db, mark_discard):
            if query.request_id:
                with running_lock:
                    running_map[query.request_id] = {"db_type": "postgres", "db": db}
            try:
                if streamable:
                    cur_name = f"dbtool_{uuid.uuid4().hex[:10]}"
                    cur = db.cursor(name=cur_name)
                    cur.itersize = min(max(page_size + 1, 200), 1000)
                else:
                    cur = db.cursor()

                try:
                    cur.execute(sql)

                    if streamable:
                        # ServerCursor only populates cur.description after the first FETCH.
                        skipped = skip_rows(cur, offset)
                        fetched = cur.fetchmany(page_size + 1)
                        columns = [d.name if hasattr(d, "name") else d[0] for d in cur.description or []]
                        types = [pg_column_type(d) for d in cur.description or []]
                    elif cur.description is None:
                        affected = cur.rowcount
                        db.commit()
                        cur.close()
                        if keyword in {"CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE", "RENAME", "COMMENT"}:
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
                    else:
                        columns = [d.name if hasattr(d, "name") else d[0] for d in cur.description]
                        types = [pg_column_type(d) for d in cur.description]
                        skipped = skip_rows(cur, offset)
                        fetched = cur.fetchmany(page_size + 1)
                finally:
                    try:
                        cur.close()
                    except Exception:  # noqa: BLE001
                        mark_discard()

                has_more = len(fetched) > page_size
                rows = [[grid_cell(v) for v in row] for row in fetched[:page_size]]

                if not has_more:
                    total: int | None = skipped + len(rows)
                elif keyword in ("SELECT", "WITH"):
                    total = _count_rows_pg(db, sql)
                else:
                    total = None
            finally:
                if query.request_id:
                    with running_lock:
                        running_map.pop(query.request_id, None)
    except error_cls:
        raise
    except Exception as exc:  # noqa: BLE001
        raise db_error_fn(exc, "postgres") from exc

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


def export_postgres(
    session: Any,
    sql: str,
    keyword: str,
    writer: Any,
    export_cell: Callable[[Any], str],
    max_rows: int,
) -> tuple[int, bool]:
    count = 0
    truncated = False
    streamable = keyword in PG_STREAMABLE_KEYWORDS
    with pooled_pg_connection(session) as (db, mark_discard):
        cur = db.cursor(name=f"dbtool_exp_{uuid.uuid4().hex[:8]}") if streamable else db.cursor()
        if streamable:
            cur.itersize = 1000
        try:
            cur.execute(sql)
            # Fetch first batch before reading cur.description (required by psycopg3 ServerCursor).
            batch = cur.fetchmany(1000)
            writer.writerow([d.name if hasattr(d, "name") else d[0] for d in cur.description or []])
            while batch and not truncated:
                for row in batch:
                    if count >= max_rows:
                        truncated = True
                        break
                    writer.writerow([export_cell(v) for v in row])
                    count += 1
                if not truncated:
                    batch = cur.fetchmany(1000)
        finally:
            try:
                cur.close()
            except Exception:  # noqa: BLE001
                mark_discard()
    return count, truncated
