#!/bin/bash
# prep073.sh (run ON spark2 after dl.sh's DL_DONE, while the old lane serves): ready the 2.5 bpw quant, write both ranks'
# weight files + token map, assemble the runtime model dir, then copy rank 0's inputs to spark1 over CX7 rail 1.
# Memory-capped like the v0.6.1 prep: both sparks run ~3-5 GiB MemAvailable while serving and earlyoom fires at ~1.2.
set -euo pipefail
B=/home/nat/tf1017; V=$B/v073; PACK=$V/pack; LANE=$V/lane
cd $V
n=$(ls $PACK/model-*-of-00041.safetensors | wc -l); [ "$n" = 41 ] || { echo "pack has $n of 41 shards" >&2; exit 1; }

echo "== serving_1017.py"; date -u
python3 -I $LANE/serving_1017.py $PACK --template $LANE/chat_template.jinja
python3 -I $LANE/serving_1017.py $PACK --template $LANE/chat_template.jinja --check

echo "== weight files (rank 0 and 1) + token map"; date -u
mkdir -p cache-r0 cache-r1
for r in 0 1; do
  ls cache-r$r/rank-cache/rank${r}of2-*.bin >/dev/null 2>&1 && { echo "rank $r exists, skipped"; continue; }
  # ponytail: rank files are written one at a time; parallel would be faster but doubles the memory footprint.
  systemd-run --user --scope -q -p MemoryHigh=2G ionice -c3 \
    env IMAGE=nvcr.io/nvidia/pytorch:26.07-py3 $V/engine-bin/node_inputs.sh $PACK $V/cache-r$r $r 2
done
ls -la cache-r0/rank-cache cache-r1/rank-cache
cmp cache-r0/dsv41_token_map.json cache-r1/dsv41_token_map.json
ln -sfn cache-r1 cache        # spark2 is rank 1

echo "== model dir"; date -u
mkdir -p model
cp -a $PACK/config.json $PACK/tokenizer.json $PACK/tokenizer_config.json $PACK/model.safetensors.index.json \
      $PACK/quantization_config.json $PACK/chat_template.jinja $PACK/serving-1017.safetensors model/
cp -a $PACK/model-00041-of-00041.safetensors model/           # the vision tower shard, rank 0 loads it at start

echo "== to spark1 over rail 1"; date -u
H1=$(ssh -n -o BatchMode=yes nat@spark.${LOCAL} ip -4 -o addr show dev enp1s0f0np0 | awk '{print $4}' | cut -d/ -f1)
ssh -n -o BatchMode=yes nat@spark.${LOCAL} "mkdir -p $V/cache"
rsync -a --info=progress2 --bwlimit=800M --rsync-path="systemd-run --user --scope -q -p MemoryHigh=2G rsync" \
  model engine-bin nat@$H1:$V/
rsync -a --info=progress2 --bwlimit=800M --rsync-path="systemd-run --user --scope -q -p MemoryHigh=2G rsync" \
  cache-r0/ nat@$H1:$V/cache/
date -u; echo PREP_DONE
