# SPDX-License-Identifier: AGPL-3.0-or-later
"""Authenticated enterprise employee, conversation and terminology APIs."""
import hmac
import os
from pathlib import Path
import sqlite3
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from ..services import factory_store as store

router=APIRouter(prefix="/api/factory",tags=["factory"])


def current_user(authorization: str | None=Header(default=None)):
    token=authorization.removeprefix("Bearer ").strip() if authorization else ""
    user=store.verify_session(token)
    if not user:
        raise HTTPException(401,"Employee authentication required")
    return user


def privileged(user=Depends(current_user)):
    if user["role"] not in {"manager","reviewer"}:
        raise HTTPException(403,"Reviewer or manager required")
    return user


def bootstrap(authorization: str | None=Header(default=None)):
    expected=os.getenv("FACTORY_ADMIN_TOKEN","")
    supplied=authorization.removeprefix("Bearer ").strip() if authorization else ""
    if not expected:
        raise HTTPException(503,"FACTORY_ADMIN_TOKEN not configured")
    if not supplied or not hmac.compare_digest(expected,supplied):
        raise HTTPException(401,"Bootstrap administrator token required")
    return True


class EmployeeCreate(BaseModel):
    tenant: str=Field(min_length=2,max_length=80,pattern=r"^[A-Za-z0-9_-]+$")
    username: str=Field(min_length=2,max_length=80,pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str=Field(min_length=1,max_length=120)
    password: str=Field(min_length=10,max_length=128)
    role: Literal["employee","reviewer","manager"]="employee"
    department: str=Field(default="",max_length=120)
    preferred_language: Literal["zh-CN","ar-EG","bn-BD"]="zh-CN"


@router.post("/bootstrap/employees",status_code=201)
def add_employee(body: EmployeeCreate,_=Depends(bootstrap)):
    try:
        identifier=store.create_employee(body.tenant,body.username,body.display_name,
            body.password,body.role,body.department,body.preferred_language)
        return {"id":identifier,"username":body.username,"tenant":body.tenant}
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409,"Employee username already exists") from exc
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc


class Login(BaseModel):
    tenant: str
    username: str
    password: str


@router.post("/auth/login")
def login(body: Login):
    with store.connect() as db:
        user=db.execute("SELECT * FROM employees WHERE tenant=? AND username=? AND enabled=1",
                        (body.tenant,body.username)).fetchone()
    if not user or not store.verify_password(body.password,user["password_hash"]):
        raise HTTPException(401,"Invalid credentials")
    try:
        return {"access_token":store.issue_session(user),"token_type":"bearer",
                "employee":store.public_employee(user)}
    except RuntimeError as exc:
        raise HTTPException(503,str(exc)) from exc


@router.get("/me")
def me(user=Depends(current_user)):
    return store.public_employee(user)


@router.get("/employees")
def list_employees(user=Depends(current_user)):
    with store.connect() as db:
        rows=db.execute("SELECT * FROM employees WHERE tenant=? AND enabled=1 ORDER BY display_name",
                        (user["tenant"],)).fetchall()
    return {"employees":[store.public_employee(r) for r in rows]}


class ConversationCreate(BaseModel):
    recipient_id: str


@router.post("/conversations",status_code=201)
def start_conversation(body: ConversationCreate,user=Depends(current_user)):
    try:
        return {"conversation_id":store.create_conversation(user,body.recipient_id)}
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc


@router.get("/conversations")
def list_conversations(user=Depends(current_user)):
    with store.connect() as db:
        rows=db.execute("""SELECT * FROM conversations WHERE tenant=? AND (member1=? OR member2=?)
          ORDER BY created_at DESC""",(user["tenant"],user["id"],user["id"])).fetchall()
    return {"conversations":[dict(row) for row in rows]}


class MessageCreate(BaseModel):
    message_id: str
    source_language: Literal["zh-CN","ar-EG","bn-BD"]
    target_language: Literal["zh-CN","ar-EG","bn-BD"]
    source_text: str=Field(min_length=1,max_length=5000)


@router.post("/conversations/{conversation_id}/messages",status_code=201)
async def send_text(conversation_id:str,body:MessageCreate,user=Depends(current_user)):
    """Durably record and translate one message. PTT audio will reuse the same message ID."""
    try:
        row=store.create_message(user,conversation_id,body.message_id,
            body.source_language,body.target_language,body.source_text)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from exc
    if row["status"]!="queued":
        return row
    from ..services.translation_service import TranslationService
    from ..services.model_registry import active_config
    from ..config import get_config
    if get_config().translation.get("mock_mode", True) and not active_config():
        raise HTTPException(503,"Real translation model not configured; mock mode disabled for employee delivery")
    # Only approved terms can influence translation; unreviewed employee feedback is excluded.
    with store.connect() as db:
        approved = db.execute("""SELECT source_term, translation, version FROM terminology
            WHERE tenant=? AND target_language=? AND status='published'
            ORDER BY source_term LIMIT 300""", (user["tenant"],body.target_language)).fetchall()
    relevant = [entry for entry in approved if entry["source_term"] in body.source_text]
    glossary = "; ".join(entry["source_term"]+" = "+entry["translation"] for entry in relevant[:8])
    hint = "Approved garment terminology: "+glossary[:180] if glossary else None
    terminology_version = str(max((entry["version"] for entry in relevant),default=0))
    translation=TranslationService()
    try:
        result=await translation.translate(body.source_text,body.source_language,body.target_language,
                                           custom_instruction=hint)
    finally:
        await translation.close()
    if not result.success:
        with store.connect() as db:
            db.execute("UPDATE messages SET status='failed' WHERE id=?",(body.message_id,))
        raise HTTPException(502,"Translation failed; message retained for recovery")
    # Avoid mock silence, and keep enterprise TTS outside PolyTalk's public media mount.
    audio_name = ""
    from ..services.tts_service import TTSService
    from ..config import get_config as config
    if config().tts.get("mock_mode", True) is False:
        from uuid import UUID
        tts = TTSService()
        format_ext = ".wav" if tts._get_provider_for_language(body.target_language) in {"piper", "supertonic"} else ".mp3"
        audio_name = str(UUID(body.message_id)) + format_ext
        private_audio = store.DB_PATH.parent / "factory_audio"
        private_audio.mkdir(parents=True, exist_ok=True)
        try:
            voice = await tts.synthesize(result.text,body.target_language,private_audio/audio_name)
            if not voice.success:
                audio_name = ""
        finally:
            await tts.close()
    with store.connect() as db:
        db.execute("""UPDATE messages SET translated_text=?,translated_audio=?,status='translated',
          model_version=?,terminology_version=? WHERE id=? AND tenant=?""",
          (result.text, audio_name, active_config()["model"] if active_config() else "environment",
           terminology_version,body.message_id,user["tenant"]))
        row = dict(db.execute("SELECT * FROM messages WHERE id=?",(body.message_id,)).fetchone())
        if row["translated_audio"]:
            row["translated_audio"] = "/api/factory/messages/" + row["id"] + "/audio"
        return row


@router.get("/messages/{message_id}/audio")
def download_audio(message_id: str,user=Depends(current_user)):
    with store.connect() as db:
        row=db.execute("SELECT * FROM messages WHERE id=? AND tenant=?",(message_id,user["tenant"])).fetchone()
    if not row or user["id"] not in {row["sender"],row["receiver"]}:
        raise HTTPException(403,"Audio not accessible")
    if not row["translated_audio"]:
        raise HTTPException(404,"No translated audio")
    audio_name=Path(row["translated_audio"]).name
    path=store.DB_PATH.parent / "factory_audio" / audio_name
    if not path.is_file():
        raise HTTPException(404,"Audio is missing")
    return FileResponse(str(path),media_type="audio/mpeg" if path.suffix==".mp3" else "audio/wav")


@router.get("/conversations/{conversation_id}/messages")
def history(conversation_id:str,limit:int=50,user=Depends(current_user)):
    with store.connect() as db:
        try:store.require_conversation(db,conversation_id,user)
        except PermissionError as exc:raise HTTPException(403,str(exc)) from exc
        rows=db.execute("""SELECT * FROM messages WHERE tenant=? AND conversation_id=?
          ORDER BY sequence_no DESC LIMIT ?""",(user["tenant"],conversation_id,max(1,min(limit,200)))).fetchall()
    messages = []
    for entry in reversed(rows):
        item = dict(entry)
        if item["translated_audio"]:
            item["translated_audio"] = "/api/factory/messages/" + item["id"] + "/audio"
        messages.append(item)
    return {"messages":messages}


@router.post("/messages/{message_id}/ack")
def acknowledge(message_id:str,user=Depends(current_user)):
    try:return store.ack(user,message_id)
    except PermissionError as exc:raise HTTPException(403,str(exc)) from exc


class FeedbackCreate(BaseModel):
    category: Literal["asr","translation","tts","other"]
    suggestion: str=Field(min_length=1,max_length=3000)


@router.post("/messages/{message_id}/feedback",status_code=201)
def submit_feedback(message_id:str,body:FeedbackCreate,user=Depends(current_user)):
    with store.connect() as db:
        row=db.execute("SELECT * FROM messages WHERE id=? AND tenant=?",(message_id,user["tenant"])).fetchone()
        if not row or user["id"] not in {row["sender"],row["receiver"]}:
            raise HTTPException(403,"Message not accessible")
        feedback_id=str(uuid.uuid4())
        db.execute("""INSERT INTO feedback(id,tenant,message_id,reporter,category,suggestion)
           VALUES(?,?,?,?,?,?)""",(feedback_id,user["tenant"],message_id,user["id"],body.category,body.suggestion))
    return {"id":feedback_id,"status":"pending"}


@router.get("/feedback")
def pending_feedback(user=Depends(privileged)):
    with store.connect() as db:
        rows=db.execute("SELECT * FROM feedback WHERE tenant=? ORDER BY created_at DESC",
                        (user["tenant"],)).fetchall()
    return {"feedback":[dict(r) for r in rows]}


class ReviewFeedback(BaseModel):
    status: Literal["approved","rejected"]


@router.post("/feedback/{feedback_id}/review")
def review_feedback(feedback_id:str,body:ReviewFeedback,user=Depends(privileged)):
    with store.connect() as db:
        cursor=db.execute("""UPDATE feedback SET status=?,reviewer=?,reviewed_at=CURRENT_TIMESTAMP
         WHERE id=? AND tenant=? AND status='pending'""",(body.status,user["id"],feedback_id,user["tenant"]))
        if not cursor.rowcount:raise HTTPException(404,"Pending feedback not found")
    return {"id":feedback_id,"status":body.status}


class TermCreate(BaseModel):
    source_term: str=Field(min_length=1,max_length=250)
    source_aliases: str=Field(default="",max_length=1000)
    target_language: Literal["ar-EG","zh-CN","bn-BD"]
    translation: str=Field(min_length=1,max_length=1000)
    meaning: str=Field(default="",max_length=2000)
    process: str=Field(default="",max_length=200)
    example: str=Field(default="",max_length=2000)


@router.post("/terminology",status_code=201)
def create_term(body:TermCreate,user=Depends(privileged)):
    term_id=str(uuid.uuid4())
    with store.connect() as db:
        db.execute("""INSERT INTO terminology(id,tenant,source_term,source_aliases,target_language,
           translation,meaning,process,example) VALUES(?,?,?,?,?,?,?,?,?)""",
           (term_id,user["tenant"],body.source_term,body.source_aliases,body.target_language,
            body.translation,body.meaning,body.process,body.example))
    return {"id":term_id,"status":"draft","version":1}


@router.get("/terminology")
def list_terms(user=Depends(current_user)):
    with store.connect() as db:
        rows=db.execute("SELECT * FROM terminology WHERE tenant=? ORDER BY created_at DESC",(user["tenant"],)).fetchall()
    return {"terms":[dict(r) for r in rows]}


class ReviewTerm(BaseModel):
    status:Literal["published","rejected"]


@router.post("/terminology/{term_id}/review")
def review_term(term_id:str,body:ReviewTerm,user=Depends(privileged)):
    with store.connect() as db:
        cursor=db.execute("""UPDATE terminology SET status=?,reviewer=?,reviewed_at=CURRENT_TIMESTAMP,version=version+1
          WHERE id=? AND tenant=? AND status='draft'""",(body.status,user["id"],term_id,user["tenant"]))
        if not cursor.rowcount:raise HTTPException(404,"Draft term not found")
    return {"id":term_id,"status":body.status}
