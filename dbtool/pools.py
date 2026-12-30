"""Low-level connection opening and timed-wait connection pools (Oracle / MySQL / PostgreSQL)."""

from __future__ import annotations

import threading
import time
from typing import Any

import oracledb

from dbtool.config import CONNECT_TIMEOUT_S, POOL_MAX, POOL_WAIT_MS
from dbtool.drivers import psycopg, pymysql
from dbtool.errors import ToolError
from dbtool.models import ConnInfo


def get_dsn(conn: ConnInfo) -> str:
    """SID-only descriptor (Easy Connect /name means service name, not SID)."""
    params = oracledb.ConnectParams(
        host=conn.host.strip(),
        port=int(conn.port or 1521),
        sid=conn.sid.strip(),
        tcp_connect_timeout=CONNECT_TIMEOUT_S,
    )
    return params.get_connect_string()


def close_mysql_quietly(db: Any) -> None:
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


def detach_mysql_stream(cur: Any, db: Any) -> None:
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


def kill_mysql_thread(conn_info: ConnInfo, thread_id: int) -> bool:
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
            close_mysql_quietly(ctrl)


def open_pg_connection(conn: ConnInfo):
    if psycopg is None:
        raise ToolError(
            '未安装 PostgreSQL 驱动（psycopg），请先运行：python -m pip install "psycopg[binary]"',
            code="driver_missing",
        )
    return psycopg.connect(
        host=conn.host.strip(),
        port=int(conn.port or 5432),
        user=conn.user.strip(),
        password=conn.password,
        dbname=conn.database.strip() or "postgres",
        connect_timeout=CONNECT_TIMEOUT_S,
        autocommit=False,
    )


def _close_pg_quietly(db: Any) -> None:
    try:
        db.close()
    except Exception:  # noqa: BLE001
        pass


def open_connection(conn: ConnInfo):
    """One-off connection (test only); session work uses the pool."""
    if conn.db_type == "mysql":
        return open_mysql_connection(conn)
    if conn.db_type == "postgres":
        return open_pg_connection(conn)
    return oracledb.connect(
        user=conn.user.strip(),
        password=conn.password,
        dsn=get_dsn(conn),
    )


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
                    close_mysql_quietly(reuse)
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
            close_mysql_quietly(db)

    def close(self, force: bool = True) -> None:  # noqa: ARG002 — matches oracledb pool signature
        with self._cond:
            self._closed = True
            idle = self._idle[:]
            self._idle.clear()
            self._cond.notify_all()
        for db in idle:
            close_mysql_quietly(db)


class PostgresPool:
    """Small thread-safe timed-wait connection pool for PostgreSQL."""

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
            return open_pg_connection(self.conn_info)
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

    def close(self, force: bool = True) -> None:  # noqa: ARG002 — matches oracledb pool signature
        with self._cond:
            self._closed = True
            idle = self._idle[:]
            self._idle.clear()
            self._cond.notify_all()
        for db in idle:
            _close_pg_quietly(db)
