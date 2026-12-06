# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encrypted, persistent LLM provider registry for administrator-managed translation."""
import ipaddress
import os
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit
from cryptography.fernet import Fernet
from fastapi import HTTPException

DB_PATH = Path(os.getenv("MODEL_REGISTRY_DB", "/app/data/model_registry.sqlite"))
SUPPORTED = {"openai_chat", "openai_responses", "anthropic_messages", "gemini_generate_content"}
TASKS = {"translation"}


def ready() -> bool:
    return bool(os.getenv("FACTORY_ADMIN_TOKEN") and os.getenv("MODEL_SECRET_KEY"))


def _cipher() -> Fernet:
    key = os.getenv("MODEL_SECRET_KEY")
    if not key:
        raise HTTPException(503, "MODEL_SECRET_KEY is not configured")
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise HTTPException(503, "Invalid MODEL_SECRET_KEY") from exc


def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(DB_PATH), timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=10000")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS models (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            api_format TEXT NOT NULL,
            base_url TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            model TEXT NOT NULL,
            key_ciphertext TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
    """)
    return connection


def validate_url(url: str) -> str:
    """Refuse credentials, fragments, public plaintext HTTP and unsafe URL schemes."""
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError("Invalid provider URL")
    host = parts.hostname.lower().rstrip(".")
    if parts.scheme == "http":
        internal = host in {"localhost", "127.0.0.1", "::1", "host.docker.internal"} or (
            "." not in host and host.replace("-", "").isalnum()
        )
        if not internal:
            raise ValueError("External providers require HTTPS")
    try:
        address = ipaddress.ip_address(host)
        if address.is_multicast or address.is_unspecified or address.is_link_local:
            raise ValueError("Unsafe provider address")
    except ValueError as err:
        if str(err) == "Unsafe provider address":
            raise
    return url.strip().rstrip("/")


def public(row) -> dict:
    data = {key: row[key] for key in (
        "id", "name", "api_format", "base_url", "endpoint", "model",
        "active", "enabled", "created_at", "updated_at"
    )}
    data["has_api_key"] = bool(row["key_ciphertext"])
    data["active"] = bool(data["active"])
    data["enabled"] = bool(data["enabled"])
    return data


def list_models() -> list[dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM models ORDER BY id DESC").fetchall()
    return [public(row) for row in rows]


def save_model(payload: dict, model_id: int | None = None) -> dict:
    name = str(payload["name"]).strip()
    fmt = payload["api_format"]
    model = str(payload["model"]).strip()
    endpoint = str(payload["endpoint"]).strip()
    if not name or len(name) > 120 or not model or len(model) > 200:
        raise ValueError("Name and model ID are required")
    if fmt not in SUPPORTED:
        raise ValueError("Unsupported API format")
    if not endpoint.startswith("/") or endpoint.startswith("//") or "://" in endpoint or len(endpoint) > 500:
        raise ValueError("Endpoint must be a relative path")
    url = validate_url(payload["base_url"])
    key = payload.get("api_key")
    with db() as conn:
        old = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone() if model_id else None
        if model_id and old is None:
            raise KeyError("Model not found")
        encrypted = _cipher().encrypt(key.encode()).decode() if key else (old["key_ciphertext"] if old else "")
        enabled = int(payload.get("enabled", True))
        if model_id:
            conn.execute("""UPDATE models SET name=?,api_format=?,base_url=?,endpoint=?,model=?,
                key_ciphertext=?,enabled=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (name, fmt, url, endpoint, model, encrypted, enabled, model_id))
        else:
            cursor = conn.execute("""INSERT INTO models(name,api_format,base_url,endpoint,model,key_ciphertext,enabled)
                VALUES(?,?,?,?,?,?,?)""", (name, fmt, url, endpoint, model, encrypted, enabled))
            model_id = cursor.lastrowid
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
    return public(row)


def activate(model_id: int) -> dict:
    with db() as conn:
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if row is None:
            raise KeyError("Model not found")
        if not row["enabled"]:
            raise ValueError("Cannot activate disabled model")
        conn.execute("UPDATE models SET active=0")
        conn.execute("UPDATE models SET active=1,updated_at=CURRENT_TIMESTAMP WHERE id=?", (model_id,))
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
    return public(row)


def delete_model(model_id: int) -> None:
    with db() as conn:
        conn.execute("DELETE FROM models WHERE id=?", (model_id,))


def active_config() -> dict | None:
    """Retrieve decrypted model credentials only in the server process."""
    if not ready() or not DB_PATH.exists():
        return None
    with db() as conn:
        row = conn.execute("SELECT * FROM models WHERE active=1 AND enabled=1 LIMIT 1").fetchone()
    if row is None:
        return None
    return {
        "base_url": row["base_url"], "endpoint": row["endpoint"],
        "api_format": row["api_format"], "model": row["model"],
        "api_key": _cipher().decrypt(row["key_ciphertext"].encode()).decode() if row["key_ciphertext"] else ""
    }


def config_for_test(model_id: int) -> dict:
    with db() as conn:
        row = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
    if row is None:
        raise KeyError("Model not found")
    return {
        "base_url": row["base_url"], "endpoint": row["endpoint"],
        "api_format": row["api_format"], "model": row["model"],
        "api_key": _cipher().decrypt(row["key_ciphertext"].encode()).decode() if row["key_ciphertext"] else ""
    }
