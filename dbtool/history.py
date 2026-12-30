"""Saved connections (connections.json) and connection-target identity helpers."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from typing import Any

from dbtool.config import HISTORY_FILE, HISTORY_LIMIT
from dbtool.models import ConnInfo, normalize_db_type

HISTORY_LOCK = threading.Lock()


def default_port(db_type: str) -> int:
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
    db_type = normalize_db_type(raw.get("db_type"))
    host = str(raw.get("host") or "").strip()
    user = str(raw.get("user") or "").strip()
    if not host or not user:
        return None
    try:
        port = int(raw.get("port") or default_port(db_type))
    except (TypeError, ValueError):
        port = default_port(db_type)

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


def conn_target(conn: ConnInfo | dict[str, Any]) -> dict[str, Any]:
    get = conn.get if isinstance(conn, dict) else lambda k: getattr(conn, k)
    db_type = normalize_db_type(get("db_type"))
    fallback_port = default_port(db_type)
    try:
        port = int(get("port") or fallback_port)
    except (TypeError, ValueError):
        port = fallback_port
    host = str(get("host") or "").strip()
    user = str(get("user") or "").strip()
    if db_type in ("mysql", "postgres"):
        database = str(get("database") or get("sid") or "").strip()
        if db_type == "postgres" and not database:
            database = "postgres"
        return {"db_type": db_type, "host": host, "port": port, "database": database, "sid": "", "user": user}
    sid = str(get("sid") or get("database") or "").strip()
    return {"db_type": "oracle", "host": host, "port": port, "sid": sid, "database": "", "user": user}


def target_key(conn: ConnInfo | dict[str, Any]) -> tuple[Any, ...]:
    t = conn_target(conn)
    if t["db_type"] in ("mysql", "postgres"):
        return (t["db_type"], t["host"], t["port"], t["database"], t["user"])
    return ("oracle", t["host"], t["port"], t["sid"].upper(), t["user"].upper())


def pool_cache_key(conn: ConnInfo) -> tuple[Any, ...]:
    pwd_hash = hashlib.sha256(conn.password.encode("utf-8")).hexdigest()
    return (target_key(conn), pwd_hash)


def same_target(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return target_key(a) == target_key(b)


def saved_password(conn: ConnInfo) -> str:
    target = conn_target(conn)
    for h in load_history():
        if same_target(h, target) and h.get("password"):
            return h["password"]
    return ""


def save_history(conn: ConnInfo) -> None:
    with HISTORY_LOCK:
        history = load_history()
        target = conn_target(conn)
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
                if same_target(h, entry) and h.get("name"):
                    entry["name"] = h["name"]
                    break

        # Never wipe an unrelated saved connection just because the form still held its old name.
        other_names = {h.get("name") for h in history if not same_target(h, entry)}
        if entry["name"] in other_names:
            base = entry["name"]
            suffix = {"mysql": "MySQL", "postgres": "PG"}.get(target["db_type"], "Oracle")
            candidate = f"{base} ({suffix})"
            n = 2
            while candidate in other_names:
                candidate = f"{base} ({n})"
                n += 1
            entry["name"] = candidate

        history = [h for h in history if not same_target(h, entry)]
        history.insert(0, entry)
        write_history(history[:HISTORY_LIMIT])
