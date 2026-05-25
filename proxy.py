"""Core proxy logic – translates and forwards requests to chatgpt.com/backend-api/codex."""

import json
import logging
import time
import uuid
from typing import Any, AsyncIterator, Dict, Optional

import httpx

from auth import AuthManager

logger = logging.getLogger("codex-gateway.proxy")

CODEX_BACKEND = "https://chatgpt.com/backend-api/codex"

AVAILABLE_MODELS = [
    "codex-mini-latest",
    "o4-mini",
    "o3",
    "gpt-4.1",
    "gpt-4.1-mini",
    "gpt-4.1-nano",
    "gpt-4o",
    "gpt-4o-mini",
]


class CodexProxy:
    """Proxies OpenAI-compatible requests to the ChatGPT Codex backend."""

    def __init__(self, auth: AuthManager) -> None:
        self.auth = auth
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(300.0, connect=30.0),
            follow_redirects=True,
        )

    async def close(self) -> None:
        await self.client.aclose()

    # ------------------------------------------------------------------
    # Header construction
    # ------------------------------------------------------------------

    async def _build_headers(self) -> Dict[str, str]:
        token = await self.auth.get_access_token()
        account_id = self.auth.get_account_id()
        headers: Dict[str, str] = {
            "authorization": f"Bearer {token}",
            "content-type": "application/json",
            "accept": "text/event-stream",
            "openai-beta": "responses=experimental",
            "originator": "codex_cli_rs",
            "user-agent": "codex/0.19.0",
            "oai-language": "en-US",
        }
        if account_id:
            headers["chatgpt-account-id"] = account_id
        return headers

    # ------------------------------------------------------------------
    # Responses API  (POST /v1/responses  →  backend-api/codex/responses)
    # ------------------------------------------------------------------

    async def forward_responses(
        self, body: Dict[str, Any], *, stream: bool = False
    ) -> Any:
        headers = await self._build_headers()
        url = f"{CODEX_BACKEND}/responses"

        if stream:
            return self._stream_sse(url, body, headers)

        resp = await self.client.post(url, json=body, headers=headers)
        resp.raise_for_status()
        return resp.json()

    async def _stream_sse(
        self, url: str, body: Dict[str, Any], headers: Dict[str, str]
    ) -> AsyncIterator[bytes]:
        async with self.client.stream("POST", url, json=body, headers=headers) as resp:
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes():
                yield chunk

    # ------------------------------------------------------------------
    # Chat Completions  →  Responses translation
    # ------------------------------------------------------------------

    def chat_to_responses_body(self, chat_body: Dict[str, Any]) -> Dict[str, Any]:
        """Translate a Chat Completions request into a Responses API request."""
        messages = chat_body.get("messages", [])
        model = chat_body.get("model", "codex-mini-latest")

        input_items: list[Dict[str, Any]] = []
        instructions: Optional[str] = None

        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")

            if role == "system":
                instructions = (
                    content if isinstance(content, str) else json.dumps(content)
                )
                continue

            if isinstance(content, str):
                parts = [{"type": "input_text", "text": content}]
            elif isinstance(content, list):
                parts = content
            else:
                parts = [{"type": "input_text", "text": str(content)}]

            input_items.append({"type": "message", "role": role, "content": parts})

        result: Dict[str, Any] = {
            "model": model,
            "input": input_items,
            "stream": chat_body.get("stream", False),
        }

        if instructions:
            result["instructions"] = instructions

        if "temperature" in chat_body:
            result["temperature"] = chat_body["temperature"]
        if "max_tokens" in chat_body:
            result["max_output_tokens"] = chat_body["max_tokens"]

        effort = chat_body.get("reasoning_effort")
        if not effort:
            reasoning = chat_body.get("reasoning")
            if isinstance(reasoning, dict):
                effort = reasoning.get("effort")
        if effort:
            result["reasoning"] = {"effort": effort}

        if "tools" in chat_body:
            result["tools"] = chat_body["tools"]
        if "tool_choice" in chat_body:
            result["tool_choice"] = chat_body["tool_choice"]

        return result

    # ------------------------------------------------------------------
    # Responses  →  Chat Completions translation
    # ------------------------------------------------------------------

    def responses_to_chat_completion(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Convert a non-streaming Responses result to Chat Completions format."""
        output = data.get("output", [])
        choices: list[Dict[str, Any]] = []

        for item in output:
            if item.get("type") != "message":
                continue
            content_parts = item.get("content", [])
            text_parts = [
                p.get("text", "")
                for p in content_parts
                if p.get("type") == "output_text"
            ]
            text = "".join(text_parts)

            message: Dict[str, Any] = {
                "role": item.get("role", "assistant"),
                "content": text,
            }

            tool_calls = self._extract_tool_calls(output)
            if tool_calls:
                message["tool_calls"] = tool_calls

            choices.append(
                {
                    "index": len(choices),
                    "message": message,
                    "finish_reason": "stop",
                }
            )

        if not choices:
            choices.append(
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": ""},
                    "finish_reason": "stop",
                }
            )

        return {
            "id": data.get("id", f"chatcmpl-{uuid.uuid4().hex[:12]}"),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": data.get("model", "codex-mini-latest"),
            "choices": choices,
            "usage": data.get("usage", {}),
        }

    @staticmethod
    def _extract_tool_calls(output: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
        calls: list[Dict[str, Any]] = []
        for item in output:
            if item.get("type") == "function_call":
                calls.append(
                    {
                        "id": item.get("call_id", f"call_{uuid.uuid4().hex[:8]}"),
                        "type": "function",
                        "function": {
                            "name": item.get("name", ""),
                            "arguments": item.get("arguments", ""),
                        },
                    }
                )
        return calls

    # ------------------------------------------------------------------
    # Streaming Chat Completions translation helpers
    # ------------------------------------------------------------------

    def stream_responses_as_chat_sse(self, raw_chunk: bytes, model: str) -> list[bytes]:
        """Translate raw Codex SSE bytes into Chat Completions SSE format.

        Returns a list of encoded SSE lines ready to send to the client.
        """
        lines = raw_chunk.decode("utf-8", errors="replace").split("\n")
        result: list[bytes] = []

        for line in lines:
            stripped = line.strip()
            if not stripped:
                result.append(b"\n")
                continue

            if stripped.startswith("data: "):
                payload = stripped[6:]
                if payload == "[DONE]":
                    result.append(b"data: [DONE]\n\n")
                    continue

                try:
                    event = json.loads(payload)
                    chat_chunk = self._responses_event_to_chat_chunk(event, model)
                    if chat_chunk:
                        result.append(f"data: {json.dumps(chat_chunk)}\n\n".encode())
                except json.JSONDecodeError:
                    result.append(line.encode() + b"\n")
            else:
                result.append(line.encode() + b"\n")

        return result

    def _responses_event_to_chat_chunk(
        self, event: Dict[str, Any], model: str
    ) -> Optional[Dict[str, Any]]:
        """Map a single Responses SSE event to a Chat Completions chunk."""
        etype = event.get("type", "")

        delta: Dict[str, Any] = {}

        if etype == "response.output_text.delta":
            delta["content"] = event.get("delta", "")
        elif etype == "response.output_text.done":
            return None
        elif etype == "response.completed":
            return {
                "id": event.get("response", {}).get(
                    "id", f"chatcmpl-{uuid.uuid4().hex[:8]}"
                ),
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
        elif etype in (
            "response.created",
            "response.in_progress",
            "response.output_item.added",
            "response.content_part.added",
        ):
            return None
        else:
            return None

        if not delta:
            return None

        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:8]}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
