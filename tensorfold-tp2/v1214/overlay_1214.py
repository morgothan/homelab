#!/usr/bin/env python3
"""overlay_1214.py PACK: write PACK/zz-exl3-overlay.safetensors, the EXL3 forms of the tensors Mia's 1214 pack keeps in
16 bits but our v0.7.4 engine's weight planner only takes as EXL3 (zig/src/families/dsv41/plan.zig `b.exl3`):
attn.compressor.wkv/wgate, attn.indexer.wk and engram.wkv on the layers that have them (13 tensors).

They are range-read from nixlab's 1214 EXL3 2.9 bpw quant (exllamav3 1.7.4, mul1 like Mia's, built for TensorFold TP2),
pinned below, so they are 1214 weights. (The 1017 originals differ, so bertholomus's 1017 EXL3 forms would be the wrong weights.)
Each EXL3 linear is self-contained (trellis + suh + svh + mul1), so mixing packs per tensor is valid. The engine maps
every *.safetensors in MODEL_DIR in name order and a later file's tensor wins; "zz-" sorts last. Standard library only.
"""
import hashlib
import json
import os
import re
import struct
import sys
import urllib.request

REPO, REV = "nixlab/DeepSeek-V4.1-Flash-1214-EXL3-2.9bpw", "307f7d7c14d2973adad44f476dbf84d3acca9b91"
OUT = "zz-exl3-overlay.safetensors"
WANT = re.compile(r"(attn\.(compressor\.wkv|compressor\.wgate|indexer\.wk)|engram\.wkv)$")


def get(f, a=None, n=None):
    req = urllib.request.Request(f"https://huggingface.co/{REPO}/resolve/{REV}/{f}")
    if os.environ.get("HF_TOKEN"):
        req.add_header("Authorization", "Bearer " + os.environ["HF_TOKEN"])
    if a is not None:
        req.add_header("Range", f"bytes={a}-{a + n - 1}")
    data = urllib.request.urlopen(req, timeout=600).read()
    if n is not None and len(data) != n:
        sys.exit(f"{f}: range read got {len(data)} of {n} bytes")
    return data


def main():
    pack = sys.argv[1]
    mia = json.load(open(os.path.join(pack, "model.safetensors.index.json")))["weight_map"]
    exl3 = {k.rsplit(".", 1)[0] for k in mia if k.endswith(".trellis")}
    prefixes = sorted(k[:-7] for k in mia if k.endswith(".weight") and WANT.search(k[:-7]) and k[:-7] not in exl3)
    nx = json.loads(get("model.safetensors.index.json"))["weight_map"]
    heads, tensors = {}, []
    for p in prefixes:
        keys = sorted(k for k in nx if k.startswith(p + "."))
        if {k[len(p) + 1:] for k in keys} != {"mul1", "suh", "svh", "trellis"}:
            sys.exit(f"{p}: nixlab has {keys}, expected the four EXL3 parts")
        for k in keys:
            f = nx[k]
            if f not in heads:
                n = struct.unpack("<Q", get(f, 0, 8))[0]
                heads[f] = (8 + n, json.loads(get(f, 8, n)))
            base, h = heads[f]
            a, b = h[k]["data_offsets"]
            tensors.append((k, h[k]["dtype"], h[k]["shape"], get(f, base + a, b - a)))
        print(p, [(t[0].rsplit(".", 1)[1], t[1], t[2]) for t in tensors[-4:]], flush=True)
    hdr, off = {}, 0
    for k, dt, shape, data in tensors:
        hdr[k] = {"dtype": dt, "shape": shape, "data_offsets": [off, off + len(data)]}
        off += len(data)
    hdr["__metadata__"] = {"format": "pt", "source": f"{REPO}@{REV[:8]}"}
    hb = json.dumps(hdr, separators=(",", ":")).encode()
    hb += b" " * (-len(hb) % 8)
    out = os.path.join(pack, OUT)
    with open(out + ".partial", "wb") as fo:
        fo.write(struct.pack("<Q", len(hb)) + hb)
        for t in tensors:
            fo.write(t[3])
    os.replace(out + ".partial", out)
    s = hashlib.sha256(open(out, "rb").read()).hexdigest()
    print(f"{OUT}: {len(prefixes)} tensors, {len(tensors)} parts, {os.path.getsize(out)} bytes, sha256 {s}")


if __name__ == "__main__":
    main()
