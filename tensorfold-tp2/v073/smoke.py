#!/usr/bin/env python3
"""smoke.py [BASE]: the homelab cutover checks gates.py does not cover. Exit 1 if any fails.
alias (consumers still send deepseek-v4-flash-0731), json_schema, json_object, guided_choice, forced tool call, image."""
import base64, json, sys, urllib.request, zlib, struct

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
MODEL = "deepseek-v4-flash-0731"


def chat(**body):
    body = {"model": MODEL, "max_tokens": 300, "temperature": 0, **body}
    req = urllib.request.Request(BASE + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)["choices"][0]["message"]


def png(w=32, h=32, rgb=(220, 20, 20)):
    raw = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def schema():
    s = {"type": "object", "properties": {"facts": {"type": "array", "items": {"type": "string"}}}, "required": ["facts"], "additionalProperties": False}
    m = chat(messages=[{"role": "user", "content": "Give me two facts about Paris."}],
             response_format={"type": "json_schema", "json_schema": {"name": "facts", "schema": s, "strict": True}})
    d = json.loads(m["content"])
    assert set(d) == {"facts"} and isinstance(d["facts"], list) and d["facts"], d


def json_object():
    m = chat(messages=[{"role": "user", "content": "Return a JSON object with keys city and country for the Eiffel Tower."}],
             response_format={"type": "json_object"})
    assert isinstance(json.loads(m["content"]), dict), m["content"]


def choice():
    m = chat(messages=[{"role": "user", "content": "Is the sky usually blue on a clear day?"}], guided_choice=["yes", "no"])
    assert m["content"].strip() in ("yes", "no"), m["content"]


def forced_tool():
    tools = [{"type": "function", "function": {"name": "get_weather", "description": "Weather for a city",
              "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
    m = chat(messages=[{"role": "user", "content": "Hello there!"}], tools=tools, tool_choice="required")
    call = m["tool_calls"][0]["function"]
    assert call["name"] == "get_weather" and "city" in json.loads(call["arguments"]), m


def image():
    url = "data:image/png;base64," + base64.b64encode(png()).decode()
    m = chat(messages=[{"role": "user", "content": [{"type": "text", "text": "What single color fills this image? One word."},
                                                     {"type": "image_url", "image_url": {"url": url}}]}], max_tokens=10)
    assert "red" in m["content"].lower(), m["content"]


fails = 0
for f in (schema, json_object, choice, forced_tool, image):
    try:
        f(); print(f"PASS {f.__name__}")
    except Exception as e:
        fails += 1; print(f"FAIL {f.__name__}: {e!r}"[:400])
sys.exit(1 if fails else 0)
