"""NVIDIA-hosted models: one JSON answer per (model, system, user, schema), cached on disk, rate limited process-wide."""
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from research.alt import DATA

URL = "https://integrate.api.nvidia.com/v1/chat/completions"
KEY_FILE = os.environ.get("NVIDIA_KEY_FILE", r"C:\Trading\secrets\nvidia.key")
RPM = float(os.environ.get("NV_RPM", "18"))
TIMEOUT = 180
_lock, _next = threading.Lock(), [0.0]
calls = {}      # model -> [made, failed], this process


def strip_fence(text):
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip()


def _wait():
    with _lock:
        at = max(time.monotonic(), _next[0])
        _next[0] = at + 60 / RPM
    time.sleep(max(0, at - time.monotonic()))


def _post(model, system, user, schema):
    body = {"model": model, "temperature": 0, "max_tokens": 16384, "reasoning_effort": "none",
            "messages": [{"role": "system", "content": "%s JSON schema: %s" % (system, json.dumps(schema))},
                         {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}}
    with open(KEY_FILE, encoding="utf-8") as f:
        key = f.read().strip()
    req = urllib.request.Request(URL, data=json.dumps(body).encode("utf-8"),
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))["choices"][0]["message"]["content"]


def ask(model, system, user, schema, post=_post):
    """Dict answer. Raises RuntimeError (never with the key) after 4 failed tries."""
    h = hashlib.sha256(json.dumps([model, system, user, schema], sort_keys=True).encode()).hexdigest()
    path = DATA / "nv" / (h + ".json")
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    stat, why = calls.setdefault(model, [0, 0]), "?"
    for attempt in range(4):
        _wait()
        stat[0] += 1
        try:
            out = json.loads(strip_fence(post(model, system, user, schema)))
            if not isinstance(out, dict):
                raise ValueError("not a JSON object")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + f".{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(out), encoding="utf-8")
            tmp.replace(path)
            return out
        except urllib.error.HTTPError as e:
            stat[1] += 1
            why = "HTTP %d" % e.code
            if e.code != 429 and e.code < 500:
                break
        except (TimeoutError, OSError, ValueError, KeyError, IndexError) as e:
            stat[1] += 1
            why = type(e).__name__
            if isinstance(e, ValueError) and attempt:
                break
        time.sleep(4 * 2 ** attempt)
    raise RuntimeError("%s: %s" % (model, why))


def many(jobs, workers=8):
    """jobs: (model, system, user, schema) tuples. Result per job: a dict, or an error string."""
    def one(j):
        try:
            return ask(*j)
        except Exception as e:
            return str(e)[:80]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(one, jobs))
