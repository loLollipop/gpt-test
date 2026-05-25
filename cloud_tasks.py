"""Cloud Tasks proxy – creates and polls Codex cloud tasks via /backend-api/wham/.

This module implements the "web Codex" flow:
  1. POST /wham/tasks → create a coding task (async, runs on OpenAI cloud)
  2. Poll GET /wham/tasks/{id} until turn_status changes from "pending"
  3. GET /wham/tasks/{id}/turns → retrieve AI output (message + diff)

The web Codex API does NOT require phone verification, unlike the Responses API.
"""

import asyncio
import json as _json
import logging
import time
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from auth import AuthManager

logger = logging.getLogger("codex-gateway.cloud-tasks")

WHAM_BASE = "https://chatgpt.com/backend-api/wham"
POLL_INTERVAL = 3.0
MAX_POLL_TIME = 600.0


class CloudTasksProxy:
    """Creates and manages Codex cloud tasks via the wham API."""

    def __init__(self, auth: AuthManager, *, proxy_url: Optional[str] = None) -> None:
        self.auth = auth
        transport = None
        if proxy_url:
            transport = httpx.AsyncHTTPTransport(proxy=proxy_url)
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=30.0),
            follow_redirects=True,
            transport=transport,
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def _headers(self) -> Dict[str, str]:
        token = await self.auth.get_access_token()
        account_id = self.auth.get_account_id()
        h: Dict[str, str] = {
            "authorization": f"Bearer {token}",
            "content-type": "application/json",
        }
        if account_id:
            h["chatgpt-account-id"] = account_id
        return h

    # ------------------------------------------------------------------
    # Core API calls
    # ------------------------------------------------------------------

    async def list_environments(self) -> List[Dict[str, Any]]:
        headers = await self._headers()
        resp = await self.client.get(f"{WHAM_BASE}/environments", headers=headers)
        resp.raise_for_status()
        return resp.json()

    async def get_usage(self) -> Dict[str, Any]:
        headers = await self._headers()
        resp = await self.client.get(f"{WHAM_BASE}/usage", headers=headers)
        resp.raise_for_status()
        return resp.json()

    async def create_task(
        self,
        *,
        environment_id: str,
        branch: str,
        prompt: str,
    ) -> Dict[str, Any]:
        headers = await self._headers()
        body = {
            "new_task": {
                "environment_id": environment_id,
                "branch": branch,
            },
            "input_items": [
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"content_type": "text", "text": prompt}],
                }
            ],
        }
        resp = await self.client.post(f"{WHAM_BASE}/tasks", json=body, headers=headers)
        resp.raise_for_status()
        return resp.json()

    async def get_task(self, task_id: str) -> Dict[str, Any]:
        headers = await self._headers()
        resp = await self.client.get(f"{WHAM_BASE}/tasks/{task_id}", headers=headers)
        resp.raise_for_status()
        return resp.json()

    async def get_task_turns(self, task_id: str) -> Dict[str, Any]:
        headers = await self._headers()
        resp = await self.client.get(
            f"{WHAM_BASE}/tasks/{task_id}/turns", headers=headers
        )
        resp.raise_for_status()
        return resp.json()

    async def list_tasks(
        self, *, limit: int = 20, environment_id: Optional[str] = None
    ) -> Dict[str, Any]:
        headers = await self._headers()
        params: Dict[str, Any] = {"limit": limit}
        if environment_id:
            params["environment_id"] = environment_id
        resp = await self.client.get(
            f"{WHAM_BASE}/tasks/list", params=params, headers=headers
        )
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------
    # Polling helpers
    # ------------------------------------------------------------------

    async def wait_for_completion(
        self, task_id: str, *, timeout: float = MAX_POLL_TIME
    ) -> Dict[str, Any]:
        """Poll a task until it completes or times out."""
        start = time.monotonic()
        while True:
            data = await self.get_task(task_id)
            task = data.get("task", data)
            status_display = task.get("task_status_display", {}).get(
                "latest_turn_status_display", {}
            )
            status = status_display.get("turn_status", "pending")
            if status not in ("pending", "in_progress", "running"):
                return data
            elapsed = time.monotonic() - start
            if elapsed >= timeout:
                raise TimeoutError(
                    f"Task {task_id} did not complete within {timeout}s (status={status})"
                )
            await asyncio.sleep(POLL_INTERVAL)

    # ------------------------------------------------------------------
    # Result extraction
    # ------------------------------------------------------------------

    @staticmethod
    def extract_result(turns_data: Dict[str, Any]) -> Dict[str, Any]:
        """Extract message text and diff from completed task turns."""
        messages: List[str] = []
        diff: Optional[str] = None
        files: List[Dict[str, Any]] = []

        for _key, turn_entry in turns_data.get("turn_mapping", {}).items():
            turn = turn_entry.get("turn", {})
            if turn.get("type") != "assistant":
                continue
            for item in turn.get("output_items", []):
                item_type = item.get("type", "")
                if item_type == "message":
                    for part in item.get("content", []):
                        if part.get("content_type") == "text" and part.get("text"):
                            messages.append(part["text"])
                elif item_type == "pr":
                    diff = item.get("output_diff", {}).get("diff")
                elif item_type == "partial_repo_snapshot":
                    for f in item.get("files", []):
                        file_entry: Dict[str, Any] = {"path": f.get("path", "")}
                        line_ranges = f.get("line_range_contents", [])
                        if line_ranges:
                            content_lines: List[str] = []
                            for lr in line_ranges:
                                content_lines.extend(lr.get("content", []))
                            file_entry["content"] = "\n".join(content_lines)
                        files.append(file_entry)

        return {
            "message": "\n\n".join(messages),
            "diff": diff,
            "files": files,
        }

    # ------------------------------------------------------------------
    # High-level: submit prompt and get result
    # ------------------------------------------------------------------

    async def run_task(
        self,
        *,
        environment_id: str,
        branch: str,
        prompt: str,
        timeout: float = MAX_POLL_TIME,
    ) -> Dict[str, Any]:
        """Create a task, wait for it to finish, and return extracted results."""
        create_resp = await self.create_task(
            environment_id=environment_id,
            branch=branch,
            prompt=prompt,
        )
        task_id = create_resp["task"]["id"]
        logger.info("Task created: %s", task_id)

        await self.wait_for_completion(task_id, timeout=timeout)
        logger.info("Task completed: %s", task_id)

        turns = await self.get_task_turns(task_id)
        result = self.extract_result(turns)
        result["task_id"] = task_id
        return result

    # ------------------------------------------------------------------
    # Chat Completions translation
    # ------------------------------------------------------------------

    def task_result_to_chat_completion(
        self, result: Dict[str, Any], *, model: str = "codex-cloud"
    ) -> Dict[str, Any]:
        """Convert a cloud task result into Chat Completions format."""
        parts: List[str] = []
        if result.get("message"):
            parts.append(result["message"])
        if result.get("diff"):
            parts.append(f"```diff\n{result['diff']}\n```")

        content = (
            "\n\n".join(parts) if parts else "(task completed with no text output)"
        )

        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {},
        }

    # ------------------------------------------------------------------
    # Streaming status updates (SSE)
    # ------------------------------------------------------------------

    async def run_task_streaming(
        self,
        *,
        environment_id: str,
        branch: str,
        prompt: str,
        model: str = "codex-cloud",
        timeout: float = MAX_POLL_TIME,
    ) -> AsyncIterator[bytes]:
        """Create a task and stream status updates as SSE events."""
        create_resp = await self.create_task(
            environment_id=environment_id,
            branch=branch,
            prompt=prompt,
        )
        task_id = create_resp["task"]["id"]
        title = create_resp["task"].get("title", "New task")

        yield _sse_chunk(
            _chat_chunk_delta(
                f"[Codex Cloud Task created: {task_id}]\n[Title: {title}]\n[Waiting for completion...]\n\n",
                model=model,
            )
        )

        start = time.monotonic()
        last_status = ""
        while True:
            data = await self.get_task(task_id)
            task = data.get("task", data)
            status_display = task.get("task_status_display", {}).get(
                "latest_turn_status_display", {}
            )
            status = status_display.get("turn_status", "pending")
            new_title = task.get("title", title)

            if status != last_status:
                last_status = status
                if new_title != title:
                    title = new_title
                    yield _sse_chunk(
                        _chat_chunk_delta(f"[Title updated: {title}]\n", model=model)
                    )
                yield _sse_chunk(
                    _chat_chunk_delta(f"[Status: {status}]\n", model=model)
                )

            if status not in ("pending", "in_progress", "running"):
                break

            elapsed = time.monotonic() - start
            if elapsed >= timeout:
                yield _sse_chunk(
                    _chat_chunk_delta("[Error: task timed out]\n", model=model)
                )
                break

            await asyncio.sleep(POLL_INTERVAL)

        turns = await self.get_task_turns(task_id)
        result = self.extract_result(turns)

        if result.get("message"):
            yield _sse_chunk(_chat_chunk_delta(f"\n{result['message']}\n", model=model))
        if result.get("diff"):
            yield _sse_chunk(
                _chat_chunk_delta(f"\n```diff\n{result['diff']}\n```\n", model=model)
            )

        yield _sse_chunk(
            {
                "id": f"chatcmpl-{uuid.uuid4().hex[:8]}",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
        )
        yield b"data: [DONE]\n\n"


# ------------------------------------------------------------------
# SSE helpers
# ------------------------------------------------------------------


def _sse_chunk(payload: Dict[str, Any]) -> bytes:
    return f"data: {_json.dumps(payload)}\n\n".encode()


def _chat_chunk_delta(content: str, *, model: str = "codex-cloud") -> Dict[str, Any]:
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:8]}",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {"role": "assistant", "content": content},
                "finish_reason": None,
            }
        ],
    }
