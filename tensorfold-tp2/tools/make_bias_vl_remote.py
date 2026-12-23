"""make_bias_vl_remote.py OUT [REVISION]: the kit's vision/gate_bias_vl.safetensors for DeepSeek-V4.1-Flash-1017,
byte-identical to the kit's tools/make_bias_vl.py, but read with HTTP range requests from Hugging Face instead of
from a local copy of the full checkpoint (the 43 bias_vl tensors are spread over 43 shards, ~230 GB we don't keep).
ponytail: same output layout as make_bias_vl.py (sorted names, packed in order, header padded to 8); diff that file if upstream changes."""
import hashlib, json, os, struct, sys, urllib.request

REPO = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
META = {"source": "deepseek-ai/DeepSeek-V4.1-Flash (MIT): the ffn.gate.bias_vl tensors, byte for byte"}


def get(url, a=None, b=None):
    req = urllib.request.Request(url)
    if a is not None:
        req.add_header("Range", f"bytes={a}-{b - 1}")
    with urllib.request.urlopen(req) as r:
        data = r.read()
    assert a is None or len(data) == b - a, (url, a, b, len(data))
    return data


def main():
    out = sys.argv[1]
    rev = sys.argv[2] if len(sys.argv) > 2 else "main"
    base = f"https://huggingface.co/{REPO}/resolve/{rev}/"
    wm = json.loads(get(base + "model.safetensors.index.json"))["weight_map"]
    names = sorted(k for k in wm if k.endswith(".ffn.gate.bias_vl"))
    headers = {}
    data, hdr, off = [], {}, 0
    for k in names:
        url = base + wm[k]
        if url not in headers:
            n = struct.unpack("<Q", get(url, 0, 8))[0]
            headers[url] = (8 + n, json.loads(get(url, 8, 8 + n)))
        start, h = headers[url]
        t = h[k]
        a, b = t["data_offsets"]
        raw = get(url, start + a, start + b)
        assert t["dtype"] == "F32", (k, t)
        hdr[k] = {"dtype": t["dtype"], "shape": t["shape"], "data_offsets": [off, off + len(raw)]}
        data.append(raw)
        off += len(raw)
    hdr["__metadata__"] = META
    js = json.dumps(hdr).encode()
    js += b" " * (-len(js) % 8)
    blob = struct.pack("<Q", len(js)) + js + b"".join(data)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "wb") as f:
        f.write(blob)
    print(f"{len(names)} tensors, {len(blob)} bytes, sha256 {hashlib.sha256(blob).hexdigest()}")


if __name__ == "__main__":
    main()
