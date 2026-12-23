#!/bin/bash
# prep-assemble.sh (run ON spark2, after dl.sh is done): build the runtime model dir and the kernel kit from the
# downloaded pack, verify the kit, then copy model/, kit/ and engram/ to spark1 over CX7 rail 1.
set -euo pipefail
B=/home/nat/tf1017
LANE=$B/lane            # this repo dir, rsynced here
PACK=$B/pack
cd $B

# Runtime model dir: everything the engine reads except the weights (those come from the rank cache).
mkdir -p model
cp -a $PACK/config.json $PACK/tokenizer.json $PACK/tokenizer_config.json $PACK/model.safetensors.index.json \
      $PACK/exl3_k_map.json $PACK/quantization_config.json $PACK/encoding model/
cp -a $PACK/model-00043-of-00043.safetensors model/           # the vision tower shard
cp -a $LANE/chat_template.jinja model/chat_template.jinja      # upstream's, byte-exact vs DeepSeek encoding.py

# Kit: recipe v0.6.1 from git + the 4 generated RoPE tables (from the HF mirror, sha-checked against rope.json)
# + the 1017 image-routing bias (range-read from the base checkpoint; expect sha 4745da4b...).
[ -d recipe ] || git clone -q --branch v0.6.1 --depth 1 https://github.com/bertholomus/deepseek-v4.1-tensorfold-tp2-2xgb10.git recipe
rsync -a recipe/kit/ kit/
for f in rope-plain-cos rope-plain-sin rope-compressed-cos rope-compressed-sin; do
  [ -f kit/$f.f32 ] || curl -sSfL -o kit/$f.f32 \
    "https://huggingface.co/bertholomus/DeepSeek-V4.1-Flash-TensorFold-TP2-2xGB10/resolve/4996441a82d95b9a7853b01a1255e1dafc926387/kit/$f.f32"
done
python3 -I $LANE/tools/make_bias_vl_remote.py kit/vision/gate_bias_vl.safetensors 1bae0e1088993b9b82de08f59de5be5a34e42170
# Expected: 222 of 223 match; the one DIFFERS is vision/gate_bias_vl.safetensors (1017's own bias, correct).
kit/tools/verify_kit.sh | tail -3 || true
for f in rope-plain-cos rope-plain-sin rope-compressed-cos rope-compressed-sin; do
  want=$(python3 -c "import json;print(json.load(open('kit/rope.json'))['$f.f32'])")
  echo "$want  kit/$f.f32" | sha256sum -c --quiet - && echo "$f ok"
done

# To spark1 over CX7 rail 1, not the mgmt LAN. Rate-capped: vLLM TP traffic shares this link while it serves;
# receiver runs in a memory-capped scope so its page cache cannot squeeze the live vLLM head.
H1=$(ssh -n -o BatchMode=yes nat@spark.${LOCAL} ip -4 -o addr show dev enp1s0f0np0 | awk '{print $4}' | cut -d/ -f1)
rsync -a --info=progress2 --bwlimit=800M --rsync-path="systemd-run --user --scope -q -p MemoryHigh=4G rsync" model kit engram nat@$H1:$B/
echo ASSEMBLE_DONE
