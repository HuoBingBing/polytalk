# SPDX-License-Identifier: AGPL-3.0-or-later
"""Factory communication: persistent tenant-scoped users, conversations, messages and review."""
import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid
from pathlib import Path

DB_PATH = Path(os.getenv("FACTORY_DB", "/app/data/factory.sqlite"))


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(DB_PATH), timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=15000")
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS employees(
      id TEXT PRIMARY KEY, tenant TEXT NOT NULL, username TEXT NOT NULL,
      display_name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'employee',
      department TEXT NOT NULL DEFAULT '', preferred_language TEXT NOT NULL DEFAULT 'zh-CN',
      password_hash TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
      UNIQUE(tenant,username));
    CREATE TABLE IF NOT EXISTS conversations(
      id TEXT PRIMARY KEY, tenant TEXT NOT NULL, member1 TEXT NOT NULL,
      member2 TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      UNIQUE(tenant,member1,member2));
    CREATE TABLE IF NOT EXISTS messages(
      id TEXT PRIMARY KEY, tenant TEXT NOT NULL, conversation_id TEXT NOT NULL,
      sender TEXT NOT NULL, receiver TEXT NOT NULL, sequence_no INTEGER NOT NULL,
      source_language TEXT NOT NULL, target_language TEXT NOT NULL,
      source_text TEXT NOT NULL DEFAULT '', translated_text TEXT NOT NULL DEFAULT '',
      source_audio TEXT NOT NULL DEFAULT '', translated_audio TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'queued',
      model_version TEXT NOT NULL DEFAULT '', terminology_version TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      delivered_at TEXT, UNIQUE(conversation_id,sequence_no));
    CREATE TABLE IF NOT EXISTS feedback(
      id TEXT PRIMARY KEY, tenant TEXT NOT NULL, message_id TEXT NOT NULL,
      reporter TEXT NOT NULL, category TEXT NOT NULL, suggestion TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending', reviewer TEXT,
      reviewed_at TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS terminology(
      id TEXT PRIMARY KEY, tenant TEXT NOT NULL, source_term TEXT NOT NULL,
      source_aliases TEXT NOT NULL DEFAULT '', target_language TEXT NOT NULL,
      translation TEXT NOT NULL, meaning TEXT NOT NULL DEFAULT '',
      process TEXT NOT NULL DEFAULT '', example TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'draft', version INTEGER NOT NULL DEFAULT 1,
      reviewer TEXT, reviewed_at TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
    """ )
    return db


def password_hash(password):
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + ":" + digest.hex()


def verify_password(password, stored):
    try:
        salt_hex, expected = stored.split(":", 1)
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, bytes.fromhex(expected))
    except (ValueError, TypeError):
        return False


def secret():
    return os.getenv("FACTORY_SESSION_SECRET") or ""


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_session(row):
    if not secret():
        raise RuntimeError("FACTORY_SESSION_SECRET missing")
    payload = {"id":row["id"],"tenant":row["tenant"],"exp":int(time.time())+8*3600}
    body = _b64(json.dumps(payload,separators=(",",":"),sort_keys=True).encode())
    signature = _b64(hmac.new(secret().encode(),body.encode(),hashlib.sha256).digest())
    return body+"."+signature


def verify_session(token):
    if not secret():
        return None
    try:
        body, signature = token.split(".", 1)
        expected = _b64(hmac.new(secret().encode(),body.encode(),hashlib.sha256).digest())
        if not hmac.compare_digest(expected,signature):
            return None
        payload = json.loads(_unb64(body))
        if int(payload["exp"]) < int(time.time()):
            return None
        with connect() as db:
            row = db.execute("SELECT * FROM employees WHERE id=? AND tenant=? AND enabled=1",
                             (payload["id"],payload["tenant"])).fetchone()
        return dict(row) if row else None
    except (ValueError, TypeError, KeyError, UnicodeError, binascii.Error):
        return None


def create_employee(tenant, username, display_name, password, role="employee", department="", language="zh-CN"):
    if role not in {"employee","reviewer","manager"} or len(password)<10:
        raise ValueError("Role invalid or password too short (min 10)")
    identifier = str(uuid.uuid4())
    with connect() as db:
        db.execute("""INSERT INTO employees(id,tenant,username,display_name,password_hash,role,department,preferred_language)
          VALUES (?,?,?,?,?,?,?,?)""",(identifier,tenant,username,display_name,password_hash(password),role,department,language))
    return identifier


def public_employee(row):
    return {key: row[key] for key in ("id","tenant","username","display_name","role","department","preferred_language","enabled")}


def require_conversation(db, conversation_id, user):
    row = db.execute("SELECT * FROM conversations WHERE id=? AND tenant=?", (conversation_id,user["tenant"])).fetchone()
    if not row or user["id"] not in {row["member1"],row["member2"]}:
        raise PermissionError("Conversation not accessible")
    return row


def create_conversation(user, other_id):
    with connect() as db:
        other = db.execute("SELECT id FROM employees WHERE id=? AND tenant=? AND enabled=1",
                           (other_id,user["tenant"])).fetchone()
        if not other or other_id==user["id"]:
            raise ValueError("Invalid recipient")
        first,second = sorted((user["id"],other_id))
        row = db.execute("SELECT id FROM conversations WHERE tenant=? AND member1=? AND member2=?",
                         (user["tenant"],first,second)).fetchone()
        if row:return row["id"]
        identifier=str(uuid.uuid4())
        try:
            db.execute("INSERT INTO conversations(id,tenant,member1,member2) VALUES (?,?,?,?)",
                       (identifier,user["tenant"],first,second))
        except sqlite3.IntegrityError:
            row=db.execute("SELECT id FROM conversations WHERE tenant=? AND member1=? AND member2=?",
                           (user["tenant"],first,second)).fetchone()
            return row["id"]
    return identifier


def create_message(user,conversation_id,message_id,source_language,target_language,source_text=""):
    try:
        uuid.UUID(message_id)
    except ValueError as exc:
        raise ValueError("message_id must be UUID") from exc
    if source_language==target_language or source_language not in {"zh-CN","ar-EG","bn-BD"} or target_language not in {"zh-CN","ar-EG","bn-BD"}:
        raise ValueError("Unsupported language pair")
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        c=require_conversation(db,conversation_id,user)
        prev=db.execute("SELECT * FROM messages WHERE id=?",(message_id,)).fetchone()
        if prev:
            if prev["sender"]!=user["id"] or prev["conversation_id"]!=conversation_id:
                raise PermissionError("Message ID is already in use")
            if (prev["source_language"]!=source_language or prev["target_language"]!=target_language
                    or prev["source_text"]!=source_text):
                raise ValueError("Message ID already assigned to different content")
            return dict(prev)
        receiver=c["member2"] if c["member1"]==user["id"] else c["member1"]
        seq=db.execute("SELECT COALESCE(MAX(sequence_no),0)+1 AS n FROM messages WHERE conversation_id=?",
                       (conversation_id,)).fetchone()["n"]
        db.execute("""INSERT INTO messages(id,tenant,conversation_id,sender,receiver,sequence_no,source_language,target_language,source_text)
          VALUES(?,?,?,?,?,?,?,?,?)""",(message_id,user["tenant"],conversation_id,user["id"],receiver,seq,source_language,target_language,source_text))
        row=db.execute("SELECT * FROM messages WHERE id=?",(message_id,)).fetchone()
        return dict(row)


def ack(user,message_id):
    with connect() as db:
        row=db.execute("SELECT * FROM messages WHERE id=? AND tenant=?",(message_id,user["tenant"])).fetchone()
        if not row or row["receiver"]!=user["id"]:
            raise PermissionError("Message not accessible")
        db.execute("""UPDATE messages SET status='delivered',delivered_at=COALESCE(delivered_at,CURRENT_TIMESTAMP)
          WHERE id=? AND status IN ('queued','translated','delivered')""",(message_id,))
        return dict(db.execute("SELECT * FROM messages WHERE id=?",(message_id,)).fetchone())
