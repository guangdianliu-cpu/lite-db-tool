"""Request models."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def normalize_db_type(v: Any) -> str:
    s = str(v or "oracle").strip().lower()
    if s in ("postgresql", "pg", "postgres"):
        return "postgres"
    if s in ("mysql", "mariadb"):
        return "mysql"
    return "oracle"


class ConnInfo(BaseModel):
    db_type: Literal["oracle", "mysql", "postgres"] = "oracle"
    name: str = ""
    host: str = ""
    port: int | None = Field(default=None, ge=1, le=65535)
    sid: str = ""
    database: str = ""
    user: str = ""
    # Empty → use the password saved for the same target.
    password: str = ""
    read_only: bool = False

    @field_validator("db_type", mode="before")
    @classmethod
    def _norm_db_type(cls, v: Any) -> str:
        return normalize_db_type(v)

    @field_validator("port", mode="before")
    @classmethod
    def _norm_port(cls, v: Any) -> Any:
        if v is None or v == "":
            return None
        return v


class SqlQuery(BaseModel):
    sql: str
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=100, ge=10, le=1000)
    session_id: str = ""
    request_id: str = ""
    confirmed: bool = False


class ExportQuery(BaseModel):
    sql: str
    session_id: str = ""


class CancelRequest(BaseModel):
    request_id: str


class DisconnectRequest(BaseModel):
    session_id: str = ""
