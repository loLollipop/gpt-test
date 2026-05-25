"""Codex Web Gateway – FastAPI server exposing OpenAI-compatible endpoints.

Usage:
    python server.py                   # reads .env
    ACCESS_TOKEN=xxx python server.py  # override via env
"""

import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from auth import AuthManager
from proxy import AVAILABLE_MODELS, CodexProxy

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(name)-28s  %(levelname)-5s  %(message)s",
)
logger = logging.getLogger("codex-gateway")

# Global singletons – initialised in lifespan
_proxy: CodexProxy | None = None


def _init_auth() -> AuthManager:
    return AuthManager(
        access_token=os.getenv("ACCESS_TOKEN"),
        session_token=os.getenv("SESSION_TOKEN"),
        auth_file=os.getenv("AUTH_FILE"),
        account_id=os.getenv("ACCOUNT_ID"),
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _proxy
    auth = _init_auth()
    _proxy = CodexProxy(auth)

    host = os.getenv("HOST", "0.0.0.0")
    port = os.getenv("PORT", "9090")
    logger.info("=== Codex Web Gateway ===")
    logger.info("Listening on http://%s:%s", host, port)
    logger.info("OpenAI base URL:  http://%s:%s/v1", host, port)
    logger.info("Health check:     http://%s:%s/health", host, port)

    yield

    await _proxy.close()


app = FastAPI(title="Codex Web Gateway", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ------------------------------------------------------------------
# Health
# ------------------------------------------------------------------


@app.get("/health")
async def health():
    return {"status": "ok"}


# ------------------------------------------------------------------
# GET /v1/models
# ------------------------------------------------------------------


@app.get("/v1/models")
async def list_models():
    return {
        "object": "list",
        "data": [
            {"id": m, "object": "model", "owned_by": "openai"} for m in AVAILABLE_MODELS
        ],
    }


# ------------------------------------------------------------------
# POST /v1/responses  (pass-through to Codex backend)
# ------------------------------------------------------------------


@app.post("/v1/responses")
async def create_response(request: Request):
    assert _proxy is not None
    body = await request.json()
    stream = body.get("stream", False)

    try:
        if stream:
            return StreamingResponse(
                _forward_stream(body),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        result = await _proxy.forward_responses(body, stream=False)
        return JSONResponse(result)
    except httpx.HTTPStatusError as exc:
        logger.error(
            "Codex backend error: %s %s",
            exc.response.status_code,
            exc.response.text[:500],
        )
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text[:1000],
        )
    except Exception as exc:
        logger.exception("Unexpected error in /v1/responses")
        raise HTTPException(status_code=502, detail=str(exc))


async def _forward_stream(body: dict) -> AsyncIterator[bytes]:
    assert _proxy is not None
    try:
        async for chunk in await _proxy.forward_responses(body, stream=True):
            yield chunk
    except httpx.HTTPStatusError as exc:
        error_payload = f'data: {{"error": "{exc.response.status_code}: {exc.response.text[:200]}"}}\n\n'
        yield error_payload.encode()


# ------------------------------------------------------------------
# POST /v1/chat/completions  (translated to Responses API)
# ------------------------------------------------------------------


@app.post("/v1/chat/completions")
async def create_chat_completion(request: Request):
    assert _proxy is not None
    body = await request.json()
    stream = body.get("stream", False)
    model = body.get("model", "codex-mini-latest")

    responses_body = _proxy.chat_to_responses_body(body)

    try:
        if stream:
            responses_body["stream"] = True
            return StreamingResponse(
                _forward_chat_stream(responses_body, model),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        result = await _proxy.forward_responses(responses_body, stream=False)
        chat_result = _proxy.responses_to_chat_completion(result)
        return JSONResponse(chat_result)
    except httpx.HTTPStatusError as exc:
        logger.error(
            "Codex backend error: %s %s",
            exc.response.status_code,
            exc.response.text[:500],
        )
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=exc.response.text[:1000],
        )
    except Exception as exc:
        logger.exception("Unexpected error in /v1/chat/completions")
        raise HTTPException(status_code=502, detail=str(exc))


async def _forward_chat_stream(
    responses_body: dict, model: str
) -> AsyncIterator[bytes]:
    assert _proxy is not None
    try:
        async for chunk in await _proxy.forward_responses(responses_body, stream=True):
            translated = _proxy.stream_responses_as_chat_sse(chunk, model)
            for line in translated:
                yield line
    except httpx.HTTPStatusError as exc:
        error_payload = f'data: {{"error": "{exc.response.status_code}: {exc.response.text[:200]}"}}\n\n'
        yield error_payload.encode()


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "server:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "9090")),
        reload=False,
    )
