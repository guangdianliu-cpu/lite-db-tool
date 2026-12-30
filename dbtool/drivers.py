"""Optional DB drivers: Oracle Instant Client (thick mode), PyMySQL and psycopg."""

from __future__ import annotations

import oracledb

from dbtool.config import CLIENT_DIR

try:
    import pymysql
    import pymysql.cursors
    from pymysql.constants import FIELD_TYPE as MYSQL_FIELD_TYPE

    MYSQL_ERROR = ""
except Exception as exc:  # noqa: BLE001 — Oracle still works without PyMySQL
    pymysql = None  # type: ignore[assignment]
    MYSQL_FIELD_TYPE = None  # type: ignore[assignment]
    MYSQL_ERROR = str(exc)

try:
    import psycopg

    PG_ERROR = ""
except Exception as exc:  # noqa: BLE001 — Oracle & MySQL still work without psycopg
    psycopg = None  # type: ignore[assignment]
    PG_ERROR = str(exc)

CLIENT_ERROR = ""
try:
    oracledb.init_oracle_client(lib_dir=CLIENT_DIR)
except Exception as exc:  # noqa: BLE001 — reported by run.py and /api/status
    CLIENT_ERROR = str(exc)

# Exact NUMBER values (amounts must not turn into 1.2345678901234568e+16),
# CLOB/BLOB fetched as str/bytes instead of LOB locators.
oracledb.defaults.fetch_decimals = True
oracledb.defaults.fetch_lobs = False
