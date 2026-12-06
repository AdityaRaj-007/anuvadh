import asyncio
import copy
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from .cases import case_lookup
from .settings import MAX_TURNS, SESSION_SECONDS


def now():
    return datetime.now(timezone.utc)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def authorize(session, token):
    if session is None or session["expires_at"] <= now():
        raise HTTPException(404, "This call has ended. Start a new call or ask for a new code.")
    hashed = token_hash(token)
    for role in ("rep", "customer"):
        if secrets.compare_digest(session["tokens"].get(role, ""), hashed):
            return role
    raise HTTPException(403, "This device does not have access to the call.")


def new_session(customer_id, language, token):
    return {
        "customer_id": customer_id,
        "customer_language": language,
        "expires_at": now() + timedelta(seconds=SESSION_SECONDS),
        "tokens": {"rep": token_hash(token)},
        "turns": [],
        "lookup": {"status": "idle"},
    }


def snapshot(session, role):
    return {
        "expires_at": session["expires_at"],
        "customer_language": session["customer_language"],
        "customer_joined": "customer" in session["tokens"],
        "turns": session["turns"],
        **({
            "lookup": case_lookup(session["lookup"], session.get("case_actions", [])),
            "case_actions": session.get("case_actions", []),
            "assist_pending": bool(session.get("pending_lookup")),
        } if role == "rep" else {}),
    }


def join_session(session, token):
    if session is None or session["expires_at"] <= now():
        raise HTTPException(404, "That code expired or could not be found.")
    if "customer" in session["tokens"]:
        raise HTTPException(409, "A customer already joined this call.")
    session["tokens"]["customer"] = token_hash(token)
    return session["customer_language"]


def append_turn(session, token, turn, simulate_customer=False):
    role = authorize(session, token)
    if role != "rep" or not simulate_customer:
        turn["speaker"] = role
    if any(previous["id"] == turn["id"] for previous in session["turns"]):
        return None
    if len(session["turns"]) >= MAX_TURNS:
        raise HTTPException(409, "This call reached the turn limit. Start a new call.")
    session["turns"].append(turn)
    session["pending_lookup"] = {"turn_id": turn["id"], "speaker": turn["speaker"]}
    if turn["speaker"] == "customer" and session["lookup"].get("intent") != "FOOD_SAFETY":
        session["lookup"] = {"status": "loading", "turn_id": turn["id"]}
    turns = copy.deepcopy(session["turns"])
    model_reports = session.get("model_food_reports", [])
    for item in turns:
        if item["id"] in model_reports:
            item["model_food_report"] = True
    return session["customer_id"], turns


def complete_lookup(session, turn_id, result):
    if not session or session["expires_at"] <= now():
        return
    pending = session.get("pending_lookup") or {}
    if pending.get("turn_id") == turn_id:
        session.pop("pending_lookup")
        if pending["speaker"] == "rep" and result["status"] in {"no_match", "error"}:
            return
    elif session["lookup"].get("turn_id") != turn_id or session["lookup"]["status"] != "loading":
        return
    if result.get("model_food_report"):
        session.setdefault("model_food_reports", []).append(turn_id)
        result = {key: value for key, value in result.items() if key != "model_food_report"}
    if session["lookup"].get("intent") == "FOOD_SAFETY" and result["status"] == "error":
        return
    session["lookup"] = {"turn_id": turn_id, **result}


def save_translations(session, turn_id, translations):
    if not session or session["expires_at"] <= now() or not translations:
        return
    for turn in session["turns"]:
        if turn["id"] == turn_id:
            turn["translations"] = {**turn.get("translations", {}), **translations}
            return


class MemorySessions:
    def __init__(self):
        self.sessions = {}
        self.lock = asyncio.Lock()

    async def create(self, code, session):
        async with self.lock:
            self.sessions = {key: value for key, value in self.sessions.items() if value["expires_at"] > now()}
            if code in self.sessions:
                return False
            self.sessions[code] = session
            return True

    async def get(self, code):
        async with self.lock:
            return copy.deepcopy(self.sessions.get(code))

    async def change(self, code, apply):
        async with self.lock:
            return apply(self.sessions.get(code))


class FirestoreSessions:
    def __init__(self, project):
        from google.cloud import firestore

        self.firestore = firestore
        self.client = firestore.AsyncClient(project=project)
        self.collection = self.client.collection("anuvadh_calls")

    async def create(self, code, session):
        from google.api_core.exceptions import AlreadyExists

        try:
            await self.collection.document(code).create(session, timeout=5)
            return True
        except AlreadyExists:
            return False

    async def get(self, code):
        return (await self.collection.document(code).get(timeout=5)).to_dict()

    async def change(self, code, apply):
        ref = self.collection.document(code)

        @self.firestore.async_transactional
        async def transact(tx):
            session = (await ref.get(transaction=tx, timeout=5)).to_dict()
            result = apply(session)
            if session is not None:
                tx.set(ref, session)
            return result

        transaction = self.client.transaction()
        return await transact(transaction)
