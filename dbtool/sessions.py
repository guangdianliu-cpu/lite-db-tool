"""Active session state, warm pool LRU cache, schema cache and running-query registry."""

from __future__ import annotations

import atexit
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import oracledb

from dbtool.config import (
    POOL_CACHE_MAX,
    POOL_IDLE_RECHECK_S,
    POOL_INCREMENT,
    POOL_MAX,
    POOL_MIN,
    POOL_WAIT_MS,
    SESSION_MAX,
)
from dbtool.errors import ToolError
from dbtool.history import (
    conn_target,
    default_port,
    pool_cache_key,
    saved_password,
    target_key,
)
from dbtool.models import ConnInfo, normalize_db_type
from dbtool.pools import MySQLPool, PostgresPool, get_dsn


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
            **conn_target(self.conn),
        }


SESSION: Session | None = None
_SESSIONS: OrderedDict[str, Session] = OrderedDict()
_POOL_LOCK = threading.Lock()
_POOL_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
SCHEMA_LOCK = threading.Lock()
SCHEMA_CACHE: OrderedDict[tuple[Any, ...], tuple[float, bytes]] = OrderedDict()

# request_id → active execution handle for /api/cancel.
# Oracle / PostgreSQL: {"db_type": "oracle"|"postgres", "db": conn}
# MySQL:               {"db_type": "mysql", "conn_info": ConnInfo, "thread_id": int, "cancel_event": Event}
RUNNING: dict[str, dict[str, Any]] = {}
RUNNING_LOCK = threading.Lock()


def prepare_conn(conn: ConnInfo) -> ConnInfo:
    """Validate fields, normalize defaults, and fill in saved password when empty."""
    db_type = normalize_db_type(conn.db_type)
    port = int(conn.port or default_port(db_type))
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


def close_session(session_id: str) -> None:
    """Close a single session without disrupting other active browser/SQL tabs."""
    global SESSION
    pool_to_close: Any = None
    with _POOL_LOCK:
        old = _SESSIONS.pop(session_id, None)
        if SESSION is not None and SESSION.id == session_id:
            SESSION = next(reversed(_SESSIONS.values()), None)
        if old is not None:
            still_used = any(s.pool is old.pool for s in _SESSIONS.values())
            if not still_used:
                drop_keys = [k for k, v in _POOL_CACHE.items() if v["pool"] is old.pool]
                for k in drop_keys:
                    _POOL_CACHE.pop(k, None)
                pool_to_close = old.pool
    if pool_to_close is not None:
        threading.Thread(target=_close_pool_quietly, args=(pool_to_close,), daemon=True).start()


def close_pool() -> None:
    global SESSION
    pools_to_close: list[Any] = []
    seen_ids: set[int] = set()
    with _POOL_LOCK:
        old, SESSION = SESSION, None
        if old is not None and id(old.pool) not in seen_ids:
            seen_ids.add(id(old.pool))
            pools_to_close.append(old.pool)
        for s in _SESSIONS.values():
            if id(s.pool) not in seen_ids:
                seen_ids.add(id(s.pool))
                pools_to_close.append(s.pool)
        _SESSIONS.clear()
        while _POOL_CACHE:
            _, entry = _POOL_CACHE.popitem(last=False)
            p = entry["pool"]
            if id(p) not in seen_ids:
                seen_ids.add(id(p))
                pools_to_close.append(p)
    with SCHEMA_LOCK:
        SCHEMA_CACHE.clear()
    for p in pools_to_close:
        _close_pool_quietly(p)


def _register_session_locked(session: Session) -> None:
    global SESSION
    _SESSIONS[session.id] = session
    _SESSIONS.move_to_end(session.id)
    while len(_SESSIONS) > SESSION_MAX:
        _SESSIONS.popitem(last=False)
    SESSION = session


def create_session(conn: ConnInfo) -> Session:
    """Switch to a warm cached pool when available, or create a new pool and cache it."""
    cache_key = pool_cache_key(conn)
    t_key = target_key(conn)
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
                _register_session_locked(session)
            return session
        # Cached pool died while idle: remove and recreate below.
        with _POOL_LOCK:
            _POOL_CACHE.pop(cache_key, None)
            dead_sids = [sid for sid, s in _SESSIONS.items() if s.pool is cached_pool]
            for sid in dead_sids:
                _SESSIONS.pop(sid, None)
        threading.Thread(target=_close_pool_quietly, args=(cached_pool,), daemon=True).start()

    # Cold path: open a new pool and validate connectivity.
    if conn.db_type == "mysql":
        new_pool: Any = MySQLPool(conn)
    elif conn.db_type == "postgres":
        new_pool = PostgresPool(conn)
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
            stale_pool = _POOL_CACHE.pop(sk)["pool"]
            evicted.append(stale_pool)
            for sid in [sid for sid, s in _SESSIONS.items() if s.pool is stale_pool]:
                _SESSIONS.pop(sid, None)
        _POOL_CACHE[cache_key] = {"pool": new_pool, "last_used": time.monotonic()}
        _POOL_CACHE.move_to_end(cache_key)
        _register_session_locked(session)
        live_pool_ids = {id(s.pool) for s in _SESSIONS.values()} | {id(new_pool)}
        if len(_POOL_CACHE) > POOL_CACHE_MAX:
            for old_k in list(_POOL_CACHE.keys()):
                if len(_POOL_CACHE) <= POOL_CACHE_MAX:
                    break
                if id(_POOL_CACHE[old_k]["pool"]) not in live_pool_ids:
                    evicted.append(_POOL_CACHE.pop(old_k)["pool"])

    for p in evicted:
        threading.Thread(target=_close_pool_quietly, args=(p,), daemon=True).start()
    return session


def require_session(expected_id: str = "") -> Session:
    """Resolve the requested session_id (supporting independent DB connections per tab/window)."""
    with _POOL_LOCK:
        if expected_id:
            session = _SESSIONS.get(expected_id)
            if session is None:
                raise ToolError("当前连接会话已失效，请重新连接", status=409, code="no_session")
            _SESSIONS.move_to_end(expected_id)
            for entry in _POOL_CACHE.values():
                if entry["pool"] is session.pool:
                    entry["last_used"] = time.monotonic()
                    break
            return session
        session = SESSION
    if session is None:
        raise ToolError("还没有连接数据库", status=409, code="no_session")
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


@contextmanager
def pooled_pg_connection(session: Session) -> Iterator[tuple[Any, Callable[[], None]]]:
    """Acquire a PostgreSQL connection with an opt-in discard callback."""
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


atexit.register(close_pool)
