#!/bin/bash
# prep1214.sh (run ON spark2 after the downloads): ready the Mia 1214 2.9 bpw pack for the v0.7.4 engine, write both
# ranks' weight files + token map, assemble the model dir, then copy rank 0's inputs + the 1214 Engram to spark1 over
# CX7 rail 1. Based on ../v073/prep073.sh. Kit and engine are reused from ~/tf1017/v073 (kit: bias_vl unchanged in 1214).
# MEMCAP: memory cap for the rank-file writers; 2G keeps them safe while the old lane still serves. MEMCAP=off once it is stopped.
set -euo pipefail
B=/home/nat/tf1214; PACK=$B/pack; LANE=$B/lane; ENG=/home/nat/tf1017/v073/engine-bin-v074
MEMCAP=${MEMCAP:-2G}
cd $B
n=$(ls $PACK/model-*-of-00041.safetensors | wc -l); [ "$n" = 41 ] || { echo "pack has $n of 41 shards" >&2; exit 1; }
for f in model-00047-of-00048.safetensors model-00048-of-00048.safetensors; do
  [ "$(stat -c %s engram/$f)" -gt 100000000000 ] || { echo "engram/$f incomplete" >&2; exit 1; }
done

echo "== serving tensors + chat template (our validated 1017 template: 1214's reference encoder renders the same text)"; date -u
python3 -I $LANE/serving_1017.py $PACK --template $LANE/chat_template.jinja
python3 -I $LANE/serving_1017.py $PACK --template $LANE/chat_template.jinja --check
# Mia keeps 13 small projections in 16 bits; our engine only plans them as EXL3. Their EXL3 forms come from nixlab's 1214 quant.
[ -s $PACK/zz-exl3-overlay.safetensors ] || HF_TOKEN=$(cat ~/.cache/huggingface/token) python3 -I $LANE/overlay_1214.py $PACK

echo "== weight files (rank 0 and 1) + token map"; date -u
mkdir -p cache-r0 cache-r1
cap() { if [ "$MEMCAP" = off ]; then "$@"; else systemd-run --user --scope -q -p MemoryHigh=$MEMCAP "$@"; fi; }
for r in 0 1; do
  ls cache-r$r/rank-cache/rank${r}of2-*.bin >/dev/null 2>&1 && { echo "rank $r exists, skipped"; continue; }
  # ponytail: one rank at a time; parallel would be faster but doubles the page-cache pressure.
  cap ionice -c3 env IMAGE=nvcr.io/nvidia/pytorch:26.07-py3 $ENG/node_inputs.sh $PACK $B/cache-r$r $r 2
done
ls -la cache-r0/rank-cache cache-r1/rank-cache
cmp cache-r0/dsv41_token_map.json cache-r1/dsv41_token_map.json
cmp cache-r0/dsv41_token_map.json /home/nat/tf1017/v073/cache/dsv41_token_map.json && echo "token map == 1017's (same tokenizer)"
ln -sfn cache-r1 cache        # spark2 is rank 1

echo "== model dir"; date -u
mkdir -p model
cp -a $PACK/config.json $PACK/tokenizer.json $PACK/tokenizer_config.json $PACK/model.safetensors.index.json \
      $PACK/quantization_config.json $PACK/chat_template.jinja $PACK/serving-1017.safetensors $PACK/zz-exl3-overlay.safetensors model/
cp -a $PACK/model-00041-of-00041.safetensors model/           # the vision tower shard, rank 0 loads it at start

echo "== to spark1 over rail 1"; date -u
H1=$(ssh -n -o BatchMode=yes -o ControlPath=none nat@spark.${LOCAL} ip -4 -o addr show dev enp1s0f0np0 | awk '{print $4}' | cut -d/ -f1)
ssh -n -o BatchMode=yes -o ControlPath=none nat@spark.${LOCAL} "mkdir -p $B/cache $B/engram"
R="rsync -a --info=progress2 --bwlimit=800M --rsync-path=\"systemd-run --user --scope -q -p MemoryHigh=2G rsync\""
eval $R model lane nat@$H1:$B/
eval $R cache-r0/ nat@$H1:$B/cache/
eval $R engram/model-00047-of-00048.safetensors engram/model-00048-of-00048.safetensors nat@$H1:$B/engram/
date -u; echo PREP_DONE
