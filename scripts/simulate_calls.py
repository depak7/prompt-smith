"""Send simulated calls to an agent: each caller gets a stable prompt version, talks for a few turns, then the call ends.

  PROMPTSMITH_API_KEY=... python scripts/simulate_calls.py --url http://localhost:8080/agents/<agent>/v1 --calls 40
"""
import argparse
import concurrent.futures as cf
import json
import os
import urllib.request

TURNS = ["Hi, who is this?", "Can you give me a quick update on the project?", "Great, thanks. Anything I should do next?"]


def post(url, key, body=None, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else b"", method="POST")
    req.add_header("Authorization", f"Bearer {key}")
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.load(r) if r.headers.get("content-type", "").startswith("application/json") else None


def one_call(i, url, key, prefix):
    call_id, user = f"{prefix}-{i}", f"{prefix}-caller-{i}"
    h = {"X-Call-Id": call_id, "X-User-Id": user}
    messages = []
    for t in TURNS:
        messages.append({"role": "user", "content": t})
        out = post(f"{url}/chat/completions", key, {"model": "x", "max_tokens": 80, "messages": messages}, h)
        messages.append({"role": "assistant", "content": out["choices"][0]["message"]["content"]})
    post(f"{url}/calls/{call_id}/end", key)
    return call_id


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--calls", type=int, default=40)
    ap.add_argument("--prefix", default="sim")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    key = os.environ["PROMPTSMITH_API_KEY"]
    with cf.ThreadPoolExecutor(a.workers) as ex:
        done = list(ex.map(lambda i: one_call(i, a.url, key, a.prefix), range(a.calls)))
    print(f"{len(done)} calls sent")
