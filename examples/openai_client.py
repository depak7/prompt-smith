"""Any OpenAI client works with PromptSmith: change only the base URL.

    uv run --with openai python examples/openai_client.py

Voice frameworks are the same one-line change, for example:
    LiveKit Agents:  openai.LLM(model="gpt-4o-mini", base_url="http://gateway:8080/agents/support/v1")
    Pipecat:         OpenAILLMService(model="gpt-4o-mini", base_url="http://gateway:8080/agents/support/v1")
    Vapi custom LLM: URL http://gateway:8080/agents/support/v1
"""

import uuid

from openai import OpenAI

client = OpenAI(base_url="http://localhost:8080/agents/appointments/v1", api_key="unused-or-your-key")
call_id = f"call-{uuid.uuid4().hex[:8]}"  # one id per phone call: pins the prompt variant for the whole call
headers = {"X-Call-Id": call_id, "X-User-Id": "caller-42"}  # optional: "X-Label": "vip"

for text in ["Hi, what time do you open?", "And on Sundays?"]:
    raw = client.chat.completions.with_raw_response.create(
        model="gpt-4o-mini",
        stream=True,
        extra_headers=headers,
        messages=[{"role": "system", "content": "prompt in agent code (replaced by the flag's prompt)"},
                  {"role": "user", "content": text}],
    )
    reply = "".join(c.choices[0].delta.content or "" for c in raw.parse() if c.choices)
    print(f"[{raw.headers['x-promptsmith-variant']}] {reply}")

# Tell PromptSmith the call hung up so it is evaluated right away
# (otherwise it ends after PROMPTSMITH_CALL_IDLE_TIMEOUT_S, default 2 minutes).
client.post(f"/calls/{call_id}/end", cast_to=object, body={})
