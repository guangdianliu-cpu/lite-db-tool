"""Oracle backend: schema, table detail, routine source, execute and export."""

from __future__ import annotations

import time
from typing import Any

from dbtool.config import EXPORT_MAX_ROWS
from dbtool.errors import ToolError, db_error
from dbtool.models import SqlQuery
from dbtool.sessions import RUNNING, RUNNING_LOCK, Session, pooled_connection
from dbtool.sqlutil import (
    QUERY_KEYWORDS_ORACLE,
    SCHEMA_CHANGE_KEYWORDS,
    elapsed_ms,
    export_cell,
    fmt_dt,
    fmt_int,
    grid_cell,
    is_numeric,
    skip_rows,
)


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


def _count_rows_oracle(db: Any, sql: str) -> int | None:
    try:
        cur = db.cursor()
        cur.execute(f"SELECT COUNT(*) FROM ({sql}\n)")
        total = int(cur.fetchone()[0])
        cur.close()
        return total
    except Exception:  # noqa: BLE001 — total stays unknown, rows are still shown
        return None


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


def get_schema(session: Session) -> dict[str, Any]:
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


def get_table_detail(session: Session, owner: str, tbl: str) -> dict[str, Any]:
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
                    meta.append({"label": "估算行数", "value": fmt_int(num_rows)})
                if tbs:
                    meta.append({"label": "表空间", "value": str(tbs)})
                if partitioned == "YES":
                    meta.append({"label": "分区表", "value": "是"})
                if last_analyzed:
                    meta.append({"label": "统计时间", "value": fmt_dt(last_analyzed)})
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


def get_object_source(session: Session, owner: str, obj_name: str, obj_type: str) -> dict[str, Any]:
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
            meta.append({"label": "创建时间", "value": fmt_dt(created)})
        if last_ddl:
            meta.append({"label": "最后修改", "value": fmt_dt(last_ddl)})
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


def execute(session: Session, query: SqlQuery, sql: str, keyword: str = "") -> dict[str, Any]:
    page = query.page
    page_size = query.page_size
    offset = (page - 1) * page_size
    started = time.perf_counter()
    try:
        with pooled_connection(session) as db:
            if query.request_id:
                with RUNNING_LOCK:
                    RUNNING[query.request_id] = {"db_type": "oracle", "db": db}
            try:
                cur = db.cursor()
                used_server_paging = False
                if offset > 0 and keyword in QUERY_KEYWORDS_ORACLE:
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
                    skipped = skip_rows(cur, offset)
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
                    with RUNNING_LOCK:
                        RUNNING.pop(query.request_id, None)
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
        "elapsed_ms": elapsed_ms(started),
    }


def export(session: Session, sql: str, writer: Any, max_rows: int = EXPORT_MAX_ROWS) -> tuple[int, bool]:
    """Stream all rows of a query into a csv writer; returns (row_count, truncated)."""
    count = 0
    truncated = False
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
                if count >= max_rows:
                    truncated = True
                    break
                writer.writerow([export_cell(v) for v in row])
                count += 1
        cur.close()
    return count, truncated
