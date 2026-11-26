"""Tiny OpenAI-compatible LLM for local testing: echoes the system prompt's first words.
Also acts as a judge: answers "no" to every criterion if the caller said "cancel".

    uv run uvicorn examples.mock_llm:app --port 9000
"""

from __future__ import annotations

import asyncio
import json
import re
import time

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI()
FIRST_TOKEN_DELAY_S = 0.15
TOKEN_DELAY_S = 0.02


def _judge(body: dict) -> str | None:
    if not str(body["messages"][0].get("content", "")).startswith("You review phone calls"):
        return None
    prompt = body["messages"][1]["content"]
    keys = re.findall(r'^- "([a-z0-9_]+)":', prompt, re.MULTILINE)
    bad = "cancel" in prompt.split("Transcript:")[1].lower()
    reason = "The caller wanted to cancel and the agent ignored it." if bad else "Handled well."
    return json.dumps({k: {"answer": "no" if bad else "yes", "reason": reason} for k in keys})


def _reply(body: dict) -> str:
    if (verdict := _judge(body)) is not None:
        return verdict
    system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
    return f"[{body.get('model')}] system says: {' '.join(str(system).split()[:8])}"


@app.get("/v1/models")
async def models() -> dict:
    return {"object": "list", "data": [{"id": "mock-model", "object": "model"}]}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    text = _reply(body)
    if not body.get("stream"):
        await asyncio.sleep(FIRST_TOKEN_DELAY_S)
        return {"id": "mock", "object": "chat.completion", "created": int(time.time()), "model": body.get("model"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}

    async def gen():
        await asyncio.sleep(FIRST_TOKEN_DELAY_S)
        for word in text.split(" "):
            chunk = {"id": "mock", "object": "chat.completion.chunk", "model": body.get("model"),
                     "choices": [{"index": 0, "delta": {"content": word + " "}, "finish_reason": None}]}
            yield f"data: {json.dumps(chunk)}\n\n"
            await asyncio.sleep(TOKEN_DELAY_S)
        yield 'data: {"id":"mock","object":"chat.completion.chunk","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")
