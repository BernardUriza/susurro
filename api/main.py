import asyncio
import json
import logging
import os
import re
import secrets as secrets_mod
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("susurro.gateway")
# The Azure SDK's http_logging_policy dumps every metering write (request + all headers) at
# INFO: 2/3 of the console stream (measured 2026-12-04: 203 of 302 lines), which pushed the
# gateway's own diarize/stt lines out of the ~300-line `az containerapp logs` window in minutes.
logging.getLogger("azure").setLevel(logging.WARNING)

AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT", "").rstrip("/")
AZURE_OPENAI_KEY = os.getenv("AZURE_OPENAI_KEY", "")
AZURE_WHISPER_DEPLOYMENT = os.getenv("AZURE_WHISPER_DEPLOYMENT", "whisper")
AZURE_TTS_DEPLOYMENT = os.getenv("AZURE_TTS_DEPLOYMENT", "tts")
AZURE_TTS_MODEL = os.getenv("AZURE_TTS_MODEL", "tts-1")
AZURE_TTS_VOICE = os.getenv("AZURE_TTS_VOICE", "onyx")
AZURE_OPENAI_API_VERSION = os.getenv("AZURE_OPENAI_API_VERSION", "2024-06-01")

DEEPGRAM_API_KEY = os.getenv("DEEPGRAM_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001")

# Diarization LLM: the AIRE OpenAI gate (backlog #51), plain OpenAI shape —
# {endpoint}/chat/completions, Bearer key, "model" in the body. No Azure
# deployments/api-version: insult-openai (the old Azure upstream) was deleted 2026-10-16.
DIARIZE_ENDPOINT = os.getenv("DIARIZE_OPENAI_ENDPOINT", "https://gate.bernarduriza.com/openai/v1").rstrip("/")
DIARIZE_KEY = os.getenv("DIARIZE_OPENAI_KEY", "")
# ACOUSTIC diarization: gpt-4o-transcribe-diarize on its own Azure resource (susurro-openai-eastus2,
# GlobalStandard; the model does not exist in northcentralus). Hears the voices instead of guessing
# from text: the text route gave 6 turns for a 30-min consult and dropped 27 % of it (2026-12-04).
# Model limit: 1500 s of audio per request; ~185 s of work for 893 s of audio, so callers send
# <= 600 s pieces to stay under the Container Apps 240 s ingress timeout.
DIARIZE_AUDIO_ENDPOINT = os.getenv("DIARIZE_AUDIO_ENDPOINT", "").rstrip("/")
DIARIZE_AUDIO_KEY = os.getenv("DIARIZE_AUDIO_KEY", "")
DIARIZE_AUDIO_DEPLOYMENT = os.getenv("DIARIZE_AUDIO_DEPLOYMENT", "transcribe-diarize")
DIARIZE_AUDIO_API_VERSION = os.getenv("DIARIZE_AUDIO_API_VERSION", "2025-04-01-preview")
DIARIZE_MODEL = os.getenv("DIARIZE_MODEL", "gpt-5.4-mini")
DIARIZE_WINDOW_CHARS = int(os.getenv("DIARIZE_WINDOW_CHARS", "6000"))

PROMPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")
_PROMPT_CACHE: dict[str, tuple[float, str]] = {}


def load_prompt(name: str) -> str:
    path = os.path.join(PROMPTS_DIR, f"{name}.md")
    mtime = os.path.getmtime(path)
    cached = _PROMPT_CACHE.get(name)
    if cached and cached[0] == mtime:
        return cached[1]
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    _PROMPT_CACHE[name] = (mtime, text)
    return text

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
ONBOARDING_TOKEN = os.getenv("SUSURRO_ONBOARDING_TOKEN", "")
ONBOARDING_DAILY_LIMIT = int(os.getenv("ONBOARDING_DAILY_LIMIT", "50"))
BOOTSTRAP_KEYS = [k.strip() for k in os.getenv("SUSURRO_KEYS", "").split(",") if k.strip()]
TABLES_CONN = os.getenv("TABLES_CONN", "")

TTS_USD_PER_CHAR = 15.0 / 1_000_000
STT_USD_PER_REQUEST = 0.001
REFINE_USD_PER_REQUEST = 0.0005

GATEWAY_VERSION = os.getenv("GATEWAY_VERSION", "dev")
ALLOWED_DEPLOYMENTS = {AZURE_TTS_DEPLOYMENT, AZURE_WHISPER_DEPLOYMENT}


def _retry_after_secs() -> int:
    now = datetime.now(timezone.utc)
    tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return max(1, int((tomorrow - now).total_seconds()))


AZURE_MAX_RETRIES = int(os.getenv("AZURE_MAX_RETRIES", "3"))
AZURE_RETRY_CAP_SECS = float(os.getenv("AZURE_RETRY_CAP_SECS", "30"))


def _azure_retry_after(resp: httpx.Response, attempt: int) -> float:
    header = resp.headers.get("retry-after") or resp.headers.get("x-ratelimit-reset-requests")
    if header:
        try:
            return float(header.rstrip("s"))
        except ValueError:
            pass
    match = re.search(r"retry after (\d+) second", resp.text, re.IGNORECASE)
    if match:
        return float(match.group(1))
    return float(2**attempt)


async def azure_post(client: httpx.AsyncClient, url: str, label: str, **kwargs) -> httpx.Response:
    for attempt in range(AZURE_MAX_RETRIES + 1):
        resp = await client.post(url, **kwargs)
        if resp.status_code != 429:
            return resp
        wait = _azure_retry_after(resp, attempt)
        if attempt >= AZURE_MAX_RETRIES or wait > AZURE_RETRY_CAP_SECS:
            logger.warning("azure.%s rate limited, retries exhausted (retry_after=%.0fs)", label, wait)
            raise HTTPException(
                status_code=429,
                detail=f"Upstream {label} rate limit reached; retry in {int(wait)}s",
                headers={"Retry-After": str(int(wait))},
            )
        logger.info("azure.%s 429, waiting %.0fs then retrying (attempt %d/%d)", label, wait, attempt + 1, AZURE_MAX_RETRIES)
        await asyncio.sleep(wait)
    raise HTTPException(status_code=429, detail=f"Upstream {label} rate limit reached")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    bootstrap_keys()
    yield


app = FastAPI(
    title="Susurro Voice Gateway",
    version="2.0.0",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.monotonic()
    response = await call_next(request)
    elapsed_ms = round((time.monotonic() - started) * 1000)
    if request.url.path not in ("/health",) and not request.url.path.startswith(("/js", "/assets")):
        logger.info(
            "req method=%s path=%s status=%d ms=%d",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
    return response

_keys_table = None
_usage_table = None


def _tables():
    global _keys_table, _usage_table
    if _keys_table is None and TABLES_CONN:
        from azure.data.tables import TableServiceClient

        svc = TableServiceClient.from_connection_string(TABLES_CONN)
        _keys_table = svc.get_table_client("keys")
        _usage_table = svc.get_table_client("usage")
    return _keys_table, _usage_table


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_key_record(token: str) -> dict | None:
    keys_table, _ = _tables()
    if keys_table is None:
        if token in BOOTSTRAP_KEYS:
            return {"RowKey": token, "name": "bootstrap", "kind": "project", "daily_limit": 0, "active": True}
        return None
    from azure.core.exceptions import HttpResponseError, ResourceNotFoundError

    try:
        ent = keys_table.get_entity("key", token)
        return dict(ent) if ent.get("active", True) else None
    except ResourceNotFoundError:
        return None
    except HttpResponseError as exc:
        if exc.status_code == 400:
            logger.info("auth.malformed_token len=%d", len(token))
            return None
        raise


def count_today(key_id: str) -> int:
    _, usage_table = _tables()
    if usage_table is None:
        return 0
    rows = usage_table.query_entities(
        f"PartitionKey eq '{key_id}' and day eq '{_today()}'", select=["RowKey"]
    )
    return sum(1 for _ in rows)


def record_usage(key_id: str, endpoint: str, units: int, cost_usd: float) -> None:
    _, usage_table = _tables()
    if usage_table is None:
        return
    now = datetime.now(timezone.utc)
    usage_table.create_entity(
        {
            "PartitionKey": key_id,
            "RowKey": f"{now.isoformat()}-{uuid.uuid4().hex[:8]}",
            "day": now.strftime("%Y-%m-%d"),
            "endpoint": endpoint,
            "units": units,
            "cost_usd": cost_usd,
            "ts": now.isoformat(),
        }
    )


def gen_token() -> str:
    return "sk-susurro-" + secrets_mod.token_urlsafe(24)


def gen_claim_code() -> str:
    return "claim-" + secrets_mod.token_urlsafe(18)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_claims_table = None


def _claims_table_client():
    global _claims_table
    if _claims_table is None and TABLES_CONN:
        from azure.data.tables import TableServiceClient

        svc = TableServiceClient.from_connection_string(TABLES_CONN)
        _claims_table = svc.get_table_client("claims")
    return _claims_table


def name_in_use(name: str) -> bool:
    keys_table, _ = _tables()
    if keys_table is None:
        return False
    for k in keys_table.list_entities():
        if k.get("name") == name and k.get("active", True):
            return True
    return False


def bootstrap_keys() -> None:
    keys_table, _ = _tables()
    if keys_table is None:
        logger.warning("bootstrap.skip no TABLES_CONN — env-only key mode")
        return
    seeds = []
    if ONBOARDING_TOKEN:
        seeds.append((ONBOARDING_TOKEN, "public-onboarding", "onboarding", ONBOARDING_DAILY_LIMIT))
    for k in BOOTSTRAP_KEYS:
        seeds.append((k, "bootstrap", "project", 0))
    from azure.core.exceptions import ResourceExistsError

    for token, name, kind, limit in seeds:
        try:
            keys_table.create_entity(
                {
                    "PartitionKey": "key",
                    "RowKey": token,
                    "name": name,
                    "kind": kind,
                    "daily_limit": limit,
                    "active": True,
                    "created": _today(),
                }
            )
            logger.info("bootstrap.key.created name=%s kind=%s", name, kind)
        except ResourceExistsError:
            pass


async def read_json(request: Request) -> dict:
    raw = await request.body()
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Body is not valid JSON. Send a raw JSON object, e.g. {\"input\":\"hola\"}. "
            "On Windows cmd/PowerShell single quotes are not stripped — use a file (curl -d @body.json) or escaped double quotes.",
        )
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")
    return payload


def _key_shape_hint(presented: str) -> str:
    if not presented.startswith("sk-susurro-"):
        return (
            " A Susurro key starts with 'sk-susurro-' and is 43 chars. "
            "You presented %d chars — if you read a secrets file, send only the value "
            "after SUSURRO_KEY=, not the whole file." % len(presented)
        )
    return ""


def require_susurro_key(authorization: str = Header(default="")) -> dict:
    presented = authorization.removeprefix("Bearer ").removeprefix("bearer ").strip()
    if not presented:
        raise HTTPException(status_code=401, detail="Missing Susurro key")
    record = get_key_record(presented)
    if record is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid or inactive Susurro key." + _key_shape_hint(presented),
        )
    limit = int(record.get("daily_limit", 0) or 0)
    if limit > 0 and count_today(record["RowKey"]) >= limit:
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit reached ({limit} req/day for this key)",
            headers={"Retry-After": str(_retry_after_secs())},
        )
    return record


def require_admin(authorization: str = Header(default="")) -> None:
    presented = authorization.removeprefix("Bearer ").removeprefix("bearer ").strip()
    if not ADMIN_TOKEN or presented != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Admin token required")


def require_azure() -> None:
    if not AZURE_OPENAI_ENDPOINT or not AZURE_OPENAI_KEY:
        raise HTTPException(status_code=500, detail="Azure OpenAI not configured")


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(
        {
            "status": "live",
            "version": GATEWAY_VERSION,
            "azure_endpoint_set": bool(AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_KEY),
            "metering": bool(TABLES_CONN),
            "deepgram": bool(DEEPGRAM_API_KEY),
            "claude": bool(ANTHROPIC_API_KEY),
            "diarize": bool(DIARIZE_ENDPOINT and DIARIZE_KEY),
            "diarize_audio": bool(DIARIZE_AUDIO_ENDPOINT and DIARIZE_AUDIO_KEY),
            "note": "liveness only; GET /ready proves the real Azure voice serving contract",
        }
    )


@app.get("/ready")
async def ready() -> JSONResponse:
    if not (AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_KEY):
        return JSONResponse(status_code=503, content={"ready": False, "reason": "Azure not configured"})
    url = f"{AZURE_OPENAI_ENDPOINT}/openai/deployments/{AZURE_TTS_DEPLOYMENT}/audio/speech?api-version={AZURE_OPENAI_API_VERSION}"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                url,
                headers={"api-key": AZURE_OPENAI_KEY, "Content-Type": "application/json"},
                json={"model": AZURE_TTS_MODEL, "input": ".", "voice": AZURE_TTS_VOICE, "response_format": "mp3"},
            )
    except Exception as exc:
        return JSONResponse(status_code=503, content={"ready": False, "reason": str(exc)})
    if resp.status_code == 429:
        return JSONResponse(
            status_code=200,
            content={"ready": True, "rate_limited": True, "tts_status": 429, "tts_bytes": 0},
        )
    ok = resp.status_code == 200 and len(resp.content) > 0
    return JSONResponse(
        status_code=200 if ok else 503,
        content={"ready": ok, "tts_status": resp.status_code, "tts_bytes": len(resp.content)},
    )


def _powershell_example(url: str, body: dict | None = None, out_file: str = "", in_file: str = "", content_type: str = "application/json") -> str:
    call = (
        f"Invoke-RestMethod -Method Post -Uri '{url}'"
        ' -Headers @{ Authorization = "Bearer $env:SUSURRO_KEY" }'
        f" -ContentType '{content_type}'"
    )
    if body is not None:
        pairs = "; ".join(f"{k} = {json.dumps(v)}" for k, v in body.items())
        call = (
            "$body = @{ " + pairs + " } | ConvertTo-Json\n"
            "$bytes = [System.Text.Encoding]::UTF8.GetBytes($body)\n"
            + call
            + " -Body $bytes"
        )
    if in_file:
        call += f" -InFile {in_file}"
    if out_file:
        call += f" -OutFile {out_file}"
    return call


@app.get("/v1/discovery")
async def discovery(request: Request) -> JSONResponse:
    base = str(request.base_url).rstrip("/").replace("http://", "https://")
    return JSONResponse(
        {
            "service": "Susurro Voice Gateway",
            "purpose": "Single self-owned STT/TTS provider. Call these instead of any vendor SDK.",
            "onboarding_token": ONBOARDING_TOKEN or None,
            "auth": "Send header: Authorization: Bearer <token>. A token is 43 chars and starts with 'sk-susurro-'. If you keep it in a secrets file, send ONLY the value after SUSURRO_KEY= — the whole file contains a URL, and a '/' in the token makes the key lookup fail.",
            "windows_note": "The bash curl examples use single quotes, which cmd and PowerShell do NOT strip — sending them verbatim yields a 400 (invalid JSON body). In PowerShell, 'curl' is also an alias for Invoke-WebRequest, not real curl. Use the 'powershell' example on each endpoint instead; it sends the body as explicit UTF-8 bytes so accented Spanish survives Windows PowerShell 5.1, which otherwise encodes -Body as Latin-1.",
            "rate_limit": f"onboarding token: {ONBOARDING_DAILY_LIMIT} req/day. Ask the owner for an unlimited project key.",
            "endpoints": {
                "tts": {
                    "method": "POST",
                    "url": f"{base}/v1/tts",
                    "body": {"input": "text to speak", "voice": "onyx", "format": "mp3"},
                    "returns": "audio bytes (audio/mpeg)",
                    "curl": f'curl -X POST {base}/v1/tts -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d \'{{"input":"hola"}}\' --output out.mp3',
                    "powershell": _powershell_example(f"{base}/v1/tts", body={"input": "hola", "voice": "onyx", "format": "mp3"}, out_file="out.mp3"),
                },
                "stt": {
                    "method": "POST",
                    "url": f"{base}/v1/stt?language=es&task=transcribe",
                    "body": "raw audio bytes (Content-Type: audio/wav or audio/mpeg)",
                    "returns": {"transcript": "...", "engine": "azure-whisper", "task": "transcribe|translate"},
                    "note": "task=translate runs Whisper translation (output is always English; language is ignored). whisper engine only.",
                    "curl": f'curl -X POST "{base}/v1/stt?task=translate" -H "Authorization: Bearer $TOKEN" -H "Content-Type: audio/mpeg" --data-binary @audio.mp3',
                    "powershell": _powershell_example(f"{base}/v1/stt?task=translate", in_file="audio.mp3", content_type="audio/mpeg"),
                },
                "refine": {
                    "method": "POST",
                    "url": f"{base}/v1/refine",
                    "body": {"web_speech_text": "...", "deepgram_text": "..."},
                    "returns": {"refined": "best transcript"},
                },
                "diarize": {
                    "method": "POST",
                    "url": f"{base}/v1/diarize",
                    "body": {"transcript": "full transcript text", "num_speakers": "optional int hint"},
                    "returns": {"segments": [{"speaker": "Hablante 1", "text": "..."}], "speakers": ["..."], "num_speakers": "int"},
                    "note": "LLM speaker diarization over a transcript (text-based, not acoustic). Windows long transcripts automatically. Pair with /v1/stt for audio.",
                    "curl": f'curl -X POST {base}/v1/diarize -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d \'{{"transcript":"...","num_speakers":2}}\'',
                    "powershell": _powershell_example(f"{base}/v1/diarize", body={"transcript": "...", "num_speakers": 2}),
                },
                "diarize_audio": {
                    "method": "POST",
                    "url": f"{base}/v1/diarize-audio",
                    "body": "multipart: file (<=600 s), language?, known_speaker_names[] + known_speaker_references[] (data:audio/wav;base64 clips of 2-10 s) to keep the same labels across pieces",
                    "returns": {"segments": [{"speaker": "A", "start": 0.0, "end": 2.1, "text": "..."}], "duration": "float"},
                    "note": "ACOUSTIC diarization (gpt-4o-transcribe-diarize): hears who speaks. Prefer it over /v1/diarize for recorded audio; the CLI is `diarizar`.",
                },
            },
            "azure_openai_compatible": {
                "purpose": "Drop-in for the Azure OpenAI audio API: point an Azure-OpenAI-shaped client's endpoint here and use your susurro token as the api-key. Zero code change.",
                "tts": f"{base}/openai/deployments/tts/audio/speech",
                "stt": f"{base}/openai/deployments/whisper/audio/transcriptions",
                "auth": "Header: api-key: <token>  (Bearer also accepted)",
            },
        }
    )


@app.post("/v1/stt")
async def stt(request: Request, key: dict = Depends(require_susurro_key), engine: str = "whisper", language: str | None = None, task: str = "transcribe", format: str | None = None) -> JSONResponse:
    audio = await request.body()
    if not audio:
        raise HTTPException(status_code=400, detail="Empty audio body")
    if task not in ("transcribe", "translate"):
        raise HTTPException(status_code=400, detail="task must be 'transcribe' or 'translate'")
    content_type = request.headers.get("content-type", "audio/wav")

    if engine == "deepgram":
        if task == "translate":
            raise HTTPException(status_code=400, detail="translate is whisper-only (Azure); use engine=whisper")
        if not DEEPGRAM_API_KEY:
            raise HTTPException(status_code=500, detail="Deepgram not configured")
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                "https://api.deepgram.com/v1/listen",
                params={"model": "nova-2", "smart_format": "true", "punctuate": "true", "language": language or "es"},
                headers={"Authorization": f"Token {DEEPGRAM_API_KEY}", "Content-Type": content_type},
                content=audio,
            )
        resp.raise_for_status()
        data = resp.json()
        alt = data.get("results", {}).get("channels", [{}])[0].get("alternatives", [{}])[0]
        record_usage(key["RowKey"], "stt", len(audio), STT_USD_PER_REQUEST)
        return JSONResponse({"success": True, "transcript": alt.get("transcript", ""), "engine": "deepgram-nova-2"})

    require_azure()
    whisper_formats = {"flac", "m4a", "mp3", "mp4", "mpeg", "mpga", "oga", "ogg", "wav", "webm"}
    ext_map = {"x-m4a": "m4a", "m4a": "m4a", "mpeg": "mp3", "mp3": "mp3", "wav": "wav", "webm": "webm", "mp4": "mp4", "ogg": "ogg", "flac": "flac"}
    if format and format.lower() in whisper_formats:
        fmt = format.lower()
    else:
        fmt = next((v for k, v in ext_map.items() if k in content_type), "wav")
    filename = f"audio.{fmt}"
    operation = "translations" if task == "translate" else "transcriptions"
    url = f"{AZURE_OPENAI_ENDPOINT}/openai/deployments/{AZURE_WHISPER_DEPLOYMENT}/audio/{operation}?api-version={AZURE_OPENAI_API_VERSION}"
    data = {"language": language} if language and task == "transcribe" else None
    logger.info("stt.whisper.start task=%s fmt=%s bytes=%d lang=%s key=%s", task, fmt, len(audio), language or "auto", key.get("name"))
    async with httpx.AsyncClient(timeout=600) as client:
        resp = await azure_post(client, url, "whisper", headers={"api-key": AZURE_OPENAI_KEY}, files={"file": (filename, audio, content_type)}, data=data)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Azure whisper {resp.status_code}: {resp.text}")
    record_usage(key["RowKey"], "stt", len(audio), STT_USD_PER_REQUEST)
    return JSONResponse({"success": True, "transcript": resp.json().get("text", ""), "engine": "azure-whisper", "task": task})


@app.post("/v1/tts")
async def tts(request: Request, key: dict = Depends(require_susurro_key)) -> Response:
    require_azure()
    payload = await read_json(request)
    text = (payload.get("input") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Missing 'input' text")
    response_format = payload.get("format", "mp3")
    url = f"{AZURE_OPENAI_ENDPOINT}/openai/deployments/{AZURE_TTS_DEPLOYMENT}/audio/speech?api-version={AZURE_OPENAI_API_VERSION}"
    logger.info("tts.start chars=%d voice=%s key=%s", len(text), payload.get("voice", AZURE_TTS_VOICE), key.get("name"))
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await azure_post(
            client,
            url,
            "tts",
            headers={"api-key": AZURE_OPENAI_KEY, "Content-Type": "application/json"},
            json={"model": AZURE_TTS_MODEL, "input": text, "voice": payload.get("voice", AZURE_TTS_VOICE), "response_format": response_format},
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Azure tts {resp.status_code}: {resp.text}")
    record_usage(key["RowKey"], "tts", len(text), len(text) * TTS_USD_PER_CHAR)
    media_type = "audio/mpeg" if response_format == "mp3" else f"audio/{response_format}"
    return Response(content=resp.content, media_type=media_type)


@app.post("/v1/refine")
async def refine(request: Request, key: dict = Depends(require_susurro_key)) -> JSONResponse:
    if not ANTHROPIC_API_KEY:
        raise HTTPException(status_code=500, detail="Claude not configured")
    payload = await read_json(request)
    candidates = [payload.get("web_speech_text", ""), payload.get("deepgram_text", "")]
    prompt = (
        "Eres un corrector de transcripciones. Te doy variantes del mismo audio; "
        "devuelve SOLO la transcripción más fiel, sin comentarios.\n\n"
        + "\n".join(f"- {c}" for c in candidates if c)
    )
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
            json={"model": ANTHROPIC_MODEL, "max_tokens": 1024, "messages": [{"role": "user", "content": prompt}]},
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Claude {resp.status_code}: {resp.text}")
    blocks = resp.json().get("content", [])
    refined = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    record_usage(key["RowKey"], "refine", len(prompt), REFINE_USD_PER_REQUEST)
    return JSONResponse({"success": True, "refined": refined, "engine": ANTHROPIC_MODEL})


def _window_transcript(transcript: str, size: int) -> list[str]:
    if len(transcript) <= size:
        return [transcript]
    windows: list[str] = []
    remaining = transcript.strip()
    while remaining:
        if len(remaining) <= size:
            windows.append(remaining)
            break
        cut = remaining.rfind(". ", 0, size)
        if cut < size // 2:
            cut = remaining.rfind(" ", 0, size)
        if cut <= 0:
            cut = size
        windows.append(remaining[: cut + 1].strip())
        remaining = remaining[cut + 1 :].strip()
    return windows


async def _diarize_window(client: httpx.AsyncClient, system_prompt: str, window: str, roster: list[str], num_speakers: int | None) -> list[dict]:
    roster_line = f"Hablantes ya identificados (reutiliza estas etiquetas): {', '.join(roster)}.\n\n" if roster else ""
    hint = f"Pista: la conversación tiene aproximadamente {num_speakers} hablantes.\n\n" if num_speakers else ""
    user_prompt = f"{roster_line}{hint}Fragmento de transcripción:\n\n{window}"
    resp = await client.post(
        f"{DIARIZE_ENDPOINT}/chat/completions",
        headers={"Authorization": f"Bearer {DIARIZE_KEY}", "Content-Type": "application/json"},
        json={
            "model": DIARIZE_MODEL,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            # gpt-5.x wants "max_completion_tokens"; "max_tokens" is a 400 (measured against the gate 2026-10-27)
            # The reply echoes the window's text verbatim inside JSON, and gpt-5.x spends part of
            # this budget reasoning: 4000 truncated a 6000-char window mid-JSON → json.loads raised
            # → bare 500 (measured 2026-12-04 on a 15k-char consult). Headroom + split below.
            "max_completion_tokens": 16000,
            "response_format": {"type": "json_object"},
        },
    )
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Diarize LLM {resp.status_code}: {resp.text}")
    choice = resp.json()["choices"][0]
    try:
        if choice.get("finish_reason") == "length":
            raise ValueError("truncated")
        parsed = json.loads(choice["message"]["content"] or "")
    except ValueError:
        # Truncated or malformed: halve the window and diarize each half (same roster), rather
        # than losing the whole request. A window too small to halve is a real upstream failure.
        if len(window) < 400:
            raise HTTPException(status_code=502, detail=f"Diarize LLM returned unusable JSON (finish_reason={choice.get('finish_reason')})")
        halves = _window_transcript(window, len(window) // 2 + 1)
        logger.warning("diarize.split chars=%d finish=%s halves=%d", len(window), choice.get("finish_reason"), len(halves))
        out: list[dict] = []
        for half in halves:
            out += await _diarize_window(client, system_prompt, half, roster, num_speakers)
        return out
    return [s for s in parsed.get("segments", []) if s.get("text")]


@app.post("/v1/diarize")
async def diarize(request: Request, key: dict = Depends(require_susurro_key)) -> JSONResponse:
    if not (DIARIZE_ENDPOINT and DIARIZE_KEY):
        raise HTTPException(status_code=500, detail="Diarization not configured")
    payload = await read_json(request)
    transcript = (payload.get("transcript") or "").strip()
    if not transcript:
        raise HTTPException(status_code=400, detail="Missing 'transcript' text")
    num_speakers = payload.get("num_speakers")
    system_prompt = load_prompt("diarization")
    windows = _window_transcript(transcript, DIARIZE_WINDOW_CHARS)
    segments: list[dict] = []
    roster: list[str] = []
    logger.info("diarize.start chars=%d windows=%d key=%s", len(transcript), len(windows), key.get("name"))
    async with httpx.AsyncClient(timeout=120) as client:
        for window in windows:
            for seg in await _diarize_window(client, system_prompt, window, roster, num_speakers):
                speaker = seg.get("speaker", "Hablante 1")
                if speaker not in roster:
                    roster.append(speaker)
                segments.append({"speaker": speaker, "text": seg["text"]})
    record_usage(key["RowKey"], "diarize", len(transcript), REFINE_USD_PER_REQUEST)
    return JSONResponse({"success": True, "segments": segments, "speakers": roster, "num_speakers": len(roster), "engine": f"aire-{DIARIZE_MODEL}"})


@app.post("/v1/diarize-audio")
async def diarize_audio(request: Request, key: dict = Depends(require_susurro_key)) -> JSONResponse:
    if not (DIARIZE_AUDIO_ENDPOINT and DIARIZE_AUDIO_KEY):
        raise HTTPException(status_code=500, detail="Acoustic diarization not configured")
    form = await request.form()
    upload = form.get("file")
    if upload is None or isinstance(upload, str):
        raise HTTPException(status_code=400, detail="Missing 'file' part")
    audio = await upload.read()
    data: dict[str, Any] = {"model": "gpt-4o-transcribe-diarize", "response_format": "diarized_json",
                            "chunking_strategy": "auto"}
    if isinstance(form.get("language"), str) and form["language"]:
        data["language"] = form["language"]
    names = [v for v in form.getlist("known_speaker_names[]") if isinstance(v, str)]
    refs = [v for v in form.getlist("known_speaker_references[]") if isinstance(v, str)]
    if names and len(names) == len(refs):
        data["known_speaker_names[]"] = names
        data["known_speaker_references[]"] = refs
    url = (f"{DIARIZE_AUDIO_ENDPOINT}/openai/deployments/{DIARIZE_AUDIO_DEPLOYMENT}"
           f"/audio/transcriptions?api-version={DIARIZE_AUDIO_API_VERSION}")
    files = {"file": (upload.filename or "audio.mp3", audio, upload.content_type or "application/octet-stream")}
    logger.info("diarize_audio.start bytes=%d known=%d key=%s", len(audio), len(names), key.get("name"))
    async with httpx.AsyncClient(timeout=235) as client:
        resp = await azure_post(client, url, "diarize_audio", headers={"api-key": DIARIZE_AUDIO_KEY}, files=files, data=data)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Azure diarize {resp.status_code}: {resp.text[:500]}")
    r = resp.json()
    segments = [{"speaker": x.get("speaker"), "start": x.get("start"), "end": x.get("end"), "text": (x.get("text") or "").strip()}
                for x in r.get("segments") or [] if (x.get("text") or "").strip()]
    record_usage(key["RowKey"], "diarize_audio", len(audio), REFINE_USD_PER_REQUEST)
    return JSONResponse({"success": True, "segments": segments, "duration": r.get("duration"),
                         "text": r.get("text", ""), "engine": "azure-gpt-4o-transcribe-diarize"})


def require_susurro_key_compat(
    api_key: str = Header(default=""), authorization: str = Header(default="")
) -> dict:
    presented = api_key.strip() or authorization.removeprefix("Bearer ").removeprefix("bearer ").strip()
    if not presented:
        raise HTTPException(status_code=401, detail="Missing key (api-key header or Bearer)")
    record = get_key_record(presented)
    if record is None:
        raise HTTPException(status_code=401, detail="Invalid or inactive key")
    limit = int(record.get("daily_limit", 0) or 0)
    if limit > 0 and count_today(record["RowKey"]) >= limit:
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit reached ({limit}/day)",
            headers={"Retry-After": str(_retry_after_secs())},
        )
    return record


@app.post("/openai/deployments/{deployment}/audio/speech")
async def azure_compat_tts(
    deployment: str, request: Request, key: dict = Depends(require_susurro_key_compat)
) -> Response:
    require_azure()
    if deployment not in ALLOWED_DEPLOYMENTS:
        raise HTTPException(status_code=404, detail=f"Unknown deployment '{deployment}'")
    payload = await read_json(request)
    text = (payload.get("input") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Missing 'input'")
    response_format = payload.get("response_format", "mp3")
    url = f"{AZURE_OPENAI_ENDPOINT}/openai/deployments/{AZURE_TTS_DEPLOYMENT}/audio/speech?api-version={AZURE_OPENAI_API_VERSION}"
    logger.info("compat.tts deployment=%s chars=%d key=%s", deployment, len(text), key.get("name"))
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await azure_post(
            client,
            url,
            "tts",
            headers={"api-key": AZURE_OPENAI_KEY, "Content-Type": "application/json"},
            json={
                "model": payload.get("model", AZURE_TTS_MODEL),
                "input": text,
                "voice": payload.get("voice", AZURE_TTS_VOICE),
                "response_format": response_format,
            },
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Azure tts {resp.status_code}: {resp.text}")
    record_usage(key["RowKey"], "tts", len(text), len(text) * TTS_USD_PER_CHAR)
    media_type = "audio/mpeg" if response_format == "mp3" else f"audio/{response_format}"
    return Response(content=resp.content, media_type=media_type)


@app.post("/openai/deployments/{deployment}/audio/transcriptions")
async def azure_compat_stt(
    deployment: str, request: Request, key: dict = Depends(require_susurro_key_compat)
) -> JSONResponse:
    require_azure()
    if deployment not in ALLOWED_DEPLOYMENTS:
        raise HTTPException(status_code=404, detail=f"Unknown deployment '{deployment}'")
    form = await request.form()
    upload = form.get("file")
    if upload is None or isinstance(upload, str):
        raise HTTPException(status_code=400, detail="Missing 'file' part")
    audio = await upload.read()
    url = f"{AZURE_OPENAI_ENDPOINT}/openai/deployments/{AZURE_WHISPER_DEPLOYMENT}/audio/transcriptions?api-version={AZURE_OPENAI_API_VERSION}"
    files = {"file": (upload.filename or "audio.wav", audio, upload.content_type or "application/octet-stream")}
    data: dict[str, Any] = {f: form[f] for f in ("language", "prompt", "response_format", "temperature") if f in form}
    # Word-level timestamps (verbose_json only): repeated field, so forward every value.
    if granularities := [g for g in form.getlist("timestamp_granularities[]") if isinstance(g, str)]:
        data["timestamp_granularities[]"] = granularities
    logger.info("compat.stt deployment=%s bytes=%d key=%s", deployment, len(audio), key.get("name"))
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await azure_post(client, url, "whisper", headers={"api-key": AZURE_OPENAI_KEY}, files=files, data=data or None)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Azure whisper {resp.status_code}: {resp.text}")
    record_usage(key["RowKey"], "stt", len(audio), STT_USD_PER_REQUEST)
    try:
        return JSONResponse(resp.json())
    except Exception:
        return JSONResponse({"text": resp.text})


@app.get("/admin/keys", dependencies=[Depends(require_admin)])
async def admin_list_keys() -> JSONResponse:
    keys_table, usage_table = _tables()
    if keys_table is None or usage_table is None:
        raise HTTPException(status_code=500, detail="Metering not configured")
    out = []
    for ent in keys_table.list_entities():
        kid = ent["RowKey"]
        today = count_today(kid)
        total_req = 0
        total_cost = 0.0
        for u in usage_table.query_entities(f"PartitionKey eq '{kid}'", select=["cost_usd"]):
            total_req += 1
            total_cost += float(u.get("cost_usd", 0))
        out.append(
            {
                "token": kid,
                "token_preview": kid[:14] + "…",
                "name": ent.get("name"),
                "kind": ent.get("kind"),
                "daily_limit": ent.get("daily_limit"),
                "active": ent.get("active"),
                "requests_today": today,
                "requests_total": total_req,
                "est_cost_usd_total": round(total_cost, 4),
            }
        )
    return JSONResponse({"keys": out})


@app.post("/admin/keys", dependencies=[Depends(require_admin)])
async def admin_create_key(request: Request) -> JSONResponse:
    keys_table, _ = _tables()
    if keys_table is None:
        raise HTTPException(status_code=500, detail="Metering not configured")
    body = await read_json(request)
    name = (body.get("name") or "project").strip()
    daily_limit = int(body.get("daily_limit", 0) or 0)
    token = gen_token()
    keys_table.create_entity(
        {"PartitionKey": "key", "RowKey": token, "name": name, "kind": "project", "daily_limit": daily_limit, "active": True, "created": _today()}
    )
    return JSONResponse({"token": token, "name": name, "daily_limit": daily_limit})


@app.post("/admin/keys/{token}/revoke", dependencies=[Depends(require_admin)])
async def admin_revoke_key(token: str) -> JSONResponse:
    from azure.core.exceptions import ResourceNotFoundError
    from azure.data.tables import UpdateMode

    keys_table, _ = _tables()
    if keys_table is None:
        raise HTTPException(status_code=500, detail="Metering not configured")
    try:
        ent = keys_table.get_entity("key", token)
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail="Key not found")
    ent["active"] = False
    keys_table.update_entity(ent, mode=UpdateMode.MERGE)
    return JSONResponse({"revoked": token[:14] + "…", "active": False})


@app.post("/admin/claims", dependencies=[Depends(require_admin)])
async def admin_create_claim(request: Request) -> JSONResponse:
    claims = _claims_table_client()
    if claims is None:
        raise HTTPException(status_code=500, detail="Metering not configured")
    body = await read_json(request)
    name = (body.get("name") or "").strip()
    daily_limit = int(body.get("daily_limit", 0) or 0)
    if name and name_in_use(name):
        raise HTTPException(status_code=409, detail=f"Identifier '{name}' already in use")
    code = gen_claim_code()
    claims.create_entity(
        {
            "PartitionKey": "claim",
            "RowKey": code,
            "name": name,
            "daily_limit": daily_limit,
            "status": "pending",
            "created": _now_iso(),
        }
    )
    base = str(request.base_url).rstrip("/").replace("http://", "https://")
    return JSONResponse(
        {
            "claim_code": code,
            "claim_url": f"{base}/claim#{code}",
            "name": name or None,
            "note": "Give the code/URL to the app owner. On claim, a token is shown ONCE and this code is burned.",
        }
    )


@app.get("/admin/claims", dependencies=[Depends(require_admin)])
async def admin_list_claims() -> JSONResponse:
    claims = _claims_table_client()
    if claims is None:
        raise HTTPException(status_code=500, detail="Metering not configured")
    out = [
        {
            "claim_code": c["RowKey"],
            "claim_code_preview": c["RowKey"][:16] + "…",
            "name": c.get("name") or None,
            "status": c.get("status"),
            "created": c.get("created"),
            "claimed_at": c.get("claimed_at"),
        }
        for c in claims.list_entities()
    ]
    return JSONResponse({"claims": out})


@app.post("/v1/claim")
async def redeem_claim(request: Request) -> JSONResponse:
    from azure.core.exceptions import ResourceNotFoundError
    from azure.data.tables import UpdateMode

    claims = _claims_table_client()
    keys_table, _ = _tables()
    if claims is None or keys_table is None:
        raise HTTPException(status_code=500, detail="Metering not configured")
    body = await read_json(request)
    code = (body.get("claim_code") or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Missing 'claim_code'")
    try:
        claim = claims.get_entity("claim", code)
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail="Invalid claim code")
    if claim.get("status") != "pending":
        raise HTTPException(status_code=410, detail="Claim already used or disabled")
    name = (claim.get("name") or body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="This claim needs a 'name' (unique app identifier)")
    if name_in_use(name):
        raise HTTPException(status_code=409, detail=f"Identifier '{name}' already in use")
    token = gen_token()
    keys_table.create_entity(
        {
            "PartitionKey": "key",
            "RowKey": token,
            "name": name,
            "kind": "project",
            "daily_limit": int(claim.get("daily_limit", 0) or 0),
            "active": True,
            "created": _today(),
        }
    )
    claim["status"] = "claimed"
    claim["claimed_at"] = _now_iso()
    claim["claimed_name"] = name
    claims.update_entity(claim, mode=UpdateMode.MERGE)
    logger.info("claim.redeemed name=%s", name)
    return JSONResponse(
        {
            "token": token,
            "name": name,
            "warning": "Save this token now — it will NOT be shown again. This claim is now burned.",
        }
    )


@app.delete("/admin/claims/{code}", dependencies=[Depends(require_admin)])
async def admin_revoke_claim(code: str) -> JSONResponse:
    from azure.core.exceptions import ResourceNotFoundError

    claims = _claims_table_client()
    if claims is None:
        raise HTTPException(status_code=500, detail="Metering not configured")
    try:
        claims.delete_entity("claim", code)
    except ResourceNotFoundError:
        raise HTTPException(status_code=404, detail="Claim not found")
    return JSONResponse({"deleted": code[:16] + "…"})


@app.get("/admin/usage", dependencies=[Depends(require_admin)])
async def admin_usage() -> JSONResponse:
    _, usage_table = _tables()
    if usage_table is None:
        raise HTTPException(status_code=500, detail="Metering not configured")
    by_endpoint: dict[str, dict[str, float]] = {}
    total_requests = 0
    total_cost = 0.0
    for u in usage_table.list_entities():
        ep = str(u.get("endpoint", "unknown"))
        cost = float(u.get("cost_usd", 0) or 0)
        bucket = by_endpoint.setdefault(ep, {"requests": 0, "cost_usd": 0.0})
        bucket["requests"] += 1
        bucket["cost_usd"] = round(bucket["cost_usd"] + cost, 6)
        total_requests += 1
        total_cost += cost
    return JSONResponse(
        {
            "total_requests": total_requests,
            "total_cost_usd": round(total_cost, 4),
            "by_endpoint": by_endpoint,
        }
    )


@app.get("/{full_path:path}")
async def spa(full_path: str) -> FileResponse:
    candidate = os.path.normpath(os.path.join(STATIC_DIR, full_path))
    if full_path and candidate.startswith(STATIC_DIR) and os.path.isfile(candidate):
        immutable = full_path.startswith(("js/", "assets/", "wasm/"))
        cache = "public, max-age=31536000, immutable" if immutable else "no-cache"
        return FileResponse(candidate, headers={"Cache-Control": cache})
    index = os.path.join(STATIC_DIR, "index.html")
    if os.path.isfile(index):
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    raise HTTPException(status_code=404, detail="Not found")
