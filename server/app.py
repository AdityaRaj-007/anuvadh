import asyncio
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import demo_lookup, gemini_lookup
from .cases import record_case_action
from .evidence import CUSTOMERS, GoogleEvidence, SampleEvidence
from .sessions import (
    FirestoreSessions, MemorySessions, append_turn, authorize, complete_lookup,
    join_session, new_session, now, save_translations, snapshot,
)
from .settings import CLOUD, LANGUAGES, env
from .speech import MAX_AUDIO_SECONDS, transcribe
from .translate import demo_translate, gemini_translate

logger = logging.getLogger(__name__)
CODE = re.compile(r"[A-Z2-7]{8}")
TokenHeader = Annotated[str | None, Header(alias="Authorization")]


@asynccontextmanager
async def lifespan(app):
    if CLOUD:
        project = env("GOOGLE_CLOUD_PROJECT")
        env("SUPPORT_DEMO_KEY")
        for key in ("CLOUD_SQL_INSTANCE", "CLOUD_SQL_USER", "CLOUD_SQL_DATABASE"):
            env(key)
        os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "TRUE"
        os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")
        app.state.sessions = FirestoreSessions(project)
        app.state.evidence = GoogleEvidence()
    else:
        app.state.sessions = MemorySessions()
        app.state.evidence = SampleEvidence()
    try:
        yield
    finally:
        if CLOUD and app.state.evidence.connector is not None:
            await app.state.evidence.connector.close_async()


app = FastAPI(lifespan=lifespan, docs_url=None if CLOUD else "/docs", redoc_url=None)


class CreateCall(BaseModel):
    customer_id: str = Field(max_length=20)
    support_key: str = Field(default="", max_length=200)


class JoinCall(BaseModel):
    code: str = Field(max_length=16)


class Turn(BaseModel):
    id: UUID
    language: str
    text: str = Field(min_length=1, max_length=1200)
    speaker: str | None = None


MAX_SPEECH_TEXT_LENGTH = 4500


class SpeechTurn(Turn):
    text: str = Field(min_length=1, max_length=MAX_SPEECH_TEXT_LENGTH)


class CaseAction(BaseModel):
    kind: Literal["refund", "escalate"]
    order_id: str = Field(max_length=20)
    turn_id: UUID
    delivery_verified: bool = False
    payment_verified: bool = False


def validate_code(code):
    code = code.strip().upper()
    if not CODE.fullmatch(code):
        raise HTTPException(404, "Enter the eight-character call code.")
    return code


def bearer(authorization):
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not 20 <= len(token) <= 80:
        raise HTTPException(401, "Join a call first.")
    return token


@app.get("/api/config")
async def config():
    return {
        "mode": "cloud" if CLOUD else "local",
        "customers": CUSTOMERS,
    }


@app.post("/api/calls", status_code=201)
async def create_call(body: CreateCall):
    if CLOUD and not secrets.compare_digest(
        body.support_key.encode(), env("SUPPORT_DEMO_KEY").encode(),
    ):
        raise HTTPException(403, "The support access key is incorrect.")
    customer = next((row for row in CUSTOMERS if row["id"] == body.customer_id), None)
    if customer is None:
        raise HTTPException(404, "Select a demo customer.")
    token = secrets.token_urlsafe(32)
    while True:
        code = "".join(secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567") for _ in range(8))
        if await app.state.sessions.create(code, new_session(customer["id"], customer["language"], token)):
            return {"code": code, "token": token, "language": "en-IN", "customer": customer}


@app.post("/api/join")
async def join_call(body: JoinCall):
    code = validate_code(body.code)
    token = secrets.token_urlsafe(32)
    language = await app.state.sessions.change(code, lambda call: join_session(call, token))
    return {"code": code, "token": token, "language": language}


@app.get("/api/calls/{code}")
async def get_call(code: str, authorization: TokenHeader = None):
    state = await app.state.sessions.get(validate_code(code))
    return snapshot(state, authorize(state, bearer(authorization)))


async def record_turn(code, token, body):
    if body.language not in LANGUAGES or not body.text.strip():
        raise HTTPException(422, "Choose a supported language and enter a turn.")
    turn = {
        "id": str(body.id), "speaker": "customer" if body.speaker == "customer" else "rep",
        "language": body.language, "text": body.text.strip(), "at": now().isoformat(),
    }
    lookup = await app.state.sessions.change(
        code, lambda session: append_turn(session, token, turn, simulate_customer=not CLOUD),
    )
    return turn, lookup


async def fetch_lookup(lookup):
    provider = gemini_lookup if CLOUD else demo_lookup
    try:
        async with asyncio.timeout(18):
            return await provider(app.state.evidence, *lookup)
    except Exception as error:
        logger.warning("Evidence lookup failed (%s)", type(error).__name__)
        return {"status": "error", "evidence": [], "suggestion": None}


async def fetch_translations(turn):
    translator = gemini_translate if CLOUD else demo_translate
    try:
        async with asyncio.timeout(12):
            return await translator(turn["text"], turn["language"])
    except Exception as error:
        logger.warning("Turn translation failed (%s)", type(error).__name__)
        return {}


async def run_lookup(code, turn, lookup):
    if lookup is None:
        return
    result, translations = await asyncio.gather(fetch_lookup(lookup), fetch_translations(turn))

    def apply(session):
        complete_lookup(session, turn["id"], result)
        save_translations(session, turn["id"], translations)

    await app.state.sessions.change(code, apply)


@app.post("/api/calls/{code}/turns")
async def add_turn(code: str, body: Turn, authorization: TokenHeader = None):
    code = validate_code(code)
    turn, lookup = await record_turn(code, bearer(authorization), body)
    await run_lookup(code, turn, lookup)
    return {"id": turn["id"]}


@app.post("/api/calls/{code}/actions")
async def add_case_action(code: str, body: CaseAction, authorization: TokenHeader = None):
    code = validate_code(code)
    token = bearer(authorization)
    created_at = now().isoformat()

    def apply(session):
        if authorize(session, token) != "rep":
            raise HTTPException(403, "Only support can record a demo action.")
        return record_case_action(session, code, body, created_at)

    return await app.state.sessions.change(code, apply)


@app.websocket("/api/calls/{code}/audio")
async def audio(socket: WebSocket, code: str):
    await socket.accept()
    try:
        code = validate_code(code)
        if not CLOUD:
            raise HTTPException(503, "Microphones are available in Google Cloud mode.")
        start = await asyncio.wait_for(socket.receive_json(), timeout=5)
        token = bearer("Bearer " + str(start.get("token", "")))
        role = authorize(await app.state.sessions.get(code), token)
        language = start.get("language")
        rate = start.get("rate")
        if language not in LANGUAGES or not isinstance(rate, int) or not 8000 <= rate <= 48000:
            raise HTTPException(422, "Choose a supported language and microphone sample rate.")
        turn_id = UUID(start["id"])
        await socket.send_json({"type": "ready", "speaker": role, "max_seconds": MAX_AUDIO_SECONDS})
        async with asyncio.timeout(MAX_AUDIO_SECONDS + 30):
            text = await transcribe(socket, language, rate)
        if not text:
            raise HTTPException(422, "No speech was detected. Try again or type a turn.")
        if len(text) > MAX_SPEECH_TEXT_LENGTH:
            raise HTTPException(422, "The transcript is too long. Record a shorter turn and try again.")
        turn, lookup = await record_turn(code, token, SpeechTurn(id=turn_id, language=language, text=text))
        try:
            await socket.send_json({"type": "saved"})
        finally:
            await run_lookup(code, turn, lookup)
    except WebSocketDisconnect:
        return
    except Exception as error:
        logger.warning("Speech turn failed (%s)", type(error).__name__)
        try:
            await socket.send_json({
                "type": "error",
                "message": error.detail if isinstance(error, HTTPException)
                else "The microphone connection failed. Try again or type a turn.",
            })
        except (RuntimeError, WebSocketDisconnect):
            return
    try:
        await socket.close()
    except (RuntimeError, WebSocketDisconnect):
        pass


static = Path(os.getenv("WEB_DIR", Path(__file__).resolve().parents[1] / "web" / "out"))


@app.get("/")
async def home():
    return RedirectResponse("/support/")


if static.is_dir():
    app.mount("/", StaticFiles(directory=static, html=True), name="web")
else:
    @app.get("/support/")
    async def web_missing():
        raise HTTPException(503, "Build the web app with npm run build in the web folder.")
