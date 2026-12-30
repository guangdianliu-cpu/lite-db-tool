"""DB-agnostic SQL classification, cell formatting and small helpers."""

from __future__ import annotations

import json
import re
import time
from datetime import timedelta
from decimal import Decimal
from typing import Any

from dbtool.config import CELL_MAX_CHARS

_LEADING_NOISE_ORACLE = re.compile(r"^(?:\s+|--[^\n]*|/\*.*?\*/)+", re.S)
_LEADING_NOISE_MYSQL = re.compile(r"^(?:\s+|(?:--|#)[^\n]*|/\*.*?\*/)+", re.S)
DDL_KEYWORDS = {"CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE", "RENAME"}
HIGH_RISK_DDL = {"DROP", "TRUNCATE", "GRANT", "REVOKE", "RENAME"}
SCHEMA_CHANGE_KEYWORDS = DDL_KEYWORDS | {"COMMENT"}
READ_ONLY_KEYWORDS = {"SELECT", "WITH", "SHOW", "DESC", "DESCRIBE", "EXPLAIN", "VALUES", "TABLE"}
QUERY_KEYWORDS_ORACLE = {"SELECT", "WITH"}
QUERY_KEYWORDS_MYSQL = {"SELECT", "WITH", "SHOW", "DESC", "DESCRIBE", "EXPLAIN"}
QUERY_KEYWORDS_POSTGRES = {"SELECT", "WITH", "SHOW", "EXPLAIN", "VALUES", "TABLE"}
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


def is_numeric(type_label: str) -> bool:
    return type_label.split("(")[0] in _NUMERIC_TYPES


def skip_rows(cur: Any, count: int) -> int:
    skipped = 0
    while skipped < count:
        chunk = cur.fetchmany(min(1000, count - skipped))
        if not chunk:
            break
        skipped += len(chunk)
    return skipped


def elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def fmt_size(num_bytes: Any) -> str:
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


def fmt_int(val: Any) -> str:
    if val is None:
        return ""
    try:
        return f"{int(val):,}"
    except (TypeError, ValueError):
        return str(val)


def fmt_dt(val: Any) -> str:
    if val is None:
        return ""
    return str(val)[:19]


def split_table_ref(raw: str) -> tuple[str, str]:
    s = (raw or "").strip()
    if not s:
        return "", ""
    parts = [p.strip().strip('`"') for p in s.split(".", 1)]
    if len(parts) == 2 and parts[0] and parts[1]:
        return parts[0], parts[1]
    return "", s.strip('`"')
