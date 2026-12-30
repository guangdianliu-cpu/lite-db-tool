"""Paths, tunables and the shared logger."""

from __future__ import annotations

import logging
import os

APP_ID = "oracledb-tool"
APP_VERSION = "1.3"

# Project root (one level above this package): connections.json, lib/ and static/ live there.
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
POOL_CACHE_MAX = 12  # keep recent DB pools warm for instant per-tab switching
SESSION_MAX = 64  # cap concurrent session handles across browser/SQL tabs
POOL_IDLE_RECHECK_S = 45.0  # re-verify cached pool with SELECT 1 after idle gap
SCHEMA_CACHE_TTL_S = 300.0  # cache serialized /api/schema bytes for 5 min
SCHEMA_CACHE_MAX = 12
MYSQL_COUNT_TIMEOUT_S = 3.0  # avoid hanging on MySQL 5.6 derived-table materialization
PG_COUNT_TIMEOUT_MS = 3000  # avoid hanging on huge PostgreSQL COUNT(*) queries

CELL_MAX_CHARS = 10_000  # per cell in the grid; export keeps full values
EXPORT_MAX_ROWS = 200_000

log = logging.getLogger("oracledb_tool")
