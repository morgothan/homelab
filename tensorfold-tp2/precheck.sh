#!/bin/bash
# precheck.sh (run ON spark1): is the pair ready for a TP2 start? Exit 1 on any failed check. Starts nothing.
# Adapted from tonyd2wild's precheck_tp2.sh: no rail-2 runtime address (ours are netplan-permanent), and it checks
# that vLLM/sparkrun is stopped instead of their TP4 lane.
here=$(cd "$(dirname "$0")" && pwd)
source "${DSV41_CONFIG:-$here/config.env}"
read -ra N <<< "$NODES"
rc=0
bad() { echo "FAIL: $*"; rc=1; }
for t in "${N[@]}"; do
  out=$(ssh -n -o BatchMode=yes -o ControlPath=none "$t" "
    echo \"avail \$(awk '/MemAvailable/ {printf \"%.1f\", \$2/1048576}' /proc/meminfo)\"
    echo \"containers \$(docker ps --format '{{.Names}}' | tr '\n' ' ')\"
    echo \"gpuprocs \$(nvidia-smi --query-compute-apps=pid --format=csv,noheader | wc -l)\"
    echo \"port8000 \$(ss -ltnH 'sport = :$PORT' | wc -l)\"
    echo \"cache \$(ls $CACHE_DIR/rank-cache 2>/dev/null | tr '\n' ' ')\"
    echo \"token \$(ls $CACHE_DIR/dsv41_token_map.json 2>/dev/null)\"
    echo \"kit \$(ls $KIT_DIR/MANIFEST $KIT_DIR/vision/gate_bias_vl.safetensors $KIT_DIR/rope-plain-cos.f32 2>/dev/null | wc -l)\"
    echo \"model \$(ls $MODEL_DIR/config.json $MODEL_DIR/tokenizer.json $MODEL_DIR/chat_template.jinja $MODEL_DIR/model.safetensors.index.json 2>/dev/null | wc -l)\"
    echo \"engine \$(ls $ENGINE_DIR/tensorfold-native $ENGINE_DIR/tf-dsv41-lanes 2>/dev/null | wc -l)\"
    echo \"engram \$(ls $ENGRAM_DIR/model-00047-of-00048.safetensors $ENGRAM_DIR/model-00048-of-00048.safetensors 2>/dev/null | wc -l)\"
    echo \"gid3 \$(cat /sys/class/infiniband/rocep1s0f0/ports/1/gid_attrs/types/3 2>/dev/null)\"")
  echo "== $t"; echo "$out"
  echo "$out" | grep -q '^containers .*node_0\|^containers .*sparkrun' && bad "$t still runs sparkrun/vLLM containers (stop sparkrun-deepseek first)"
  echo "$out" | grep -q "^containers .*$LANE" && bad "$t already runs $LANE"
  [ "$(echo "$out" | awk '/^gpuprocs/ {print $2}')" = 0 ] || bad "$t has GPU processes"
  [ "$(echo "$out" | awk '/^port8000/ {print $2}')" = 0 ] || bad "$t has something listening on :$PORT"
  echo "$out" | grep -q '^cache rank[01]of2-' || bad "$t has no rank cache"
  echo "$out" | grep -q '^token /' || bad "$t has no token map"
  [ "$(echo "$out" | awk '/^kit/ {print $2}')" = 3 ] || bad "$t kit incomplete"
  [ "$(echo "$out" | awk '/^model/ {print $2}')" = 4 ] || bad "$t model dir incomplete"
  [ "$(echo "$out" | awk '/^engine/ {print $2}')" = 2 ] || bad "$t engine binaries missing"
  [ "$(echo "$out" | awk '/^engram/ {print $2}')" = 2 ] || bad "$t engram shards missing"
  echo "$out" | grep -q '^gid3 RoCE v2' || bad "$t GID index 3 is not RoCE v2"
  a=$(echo "$out" | awk '/^avail/ {print $2}'); awk -v a="$a" 'BEGIN{exit !(a+0 >= 108)}' || bad "$t MemAvailable $a GiB < 108 (lane needs ~99 GiB weights + pool + 12.2 GiB engine reserve)"
done
ssh -n -o BatchMode=yes -o ControlPath=none "${N[1]}" "ping -c 1 -W 1 -I enP2p1s0f0np0 \$(ssh -n -o BatchMode=yes ${N[0]#*@} ip -4 -o addr show dev enP2p1s0f0np0 | awk '{print \$4}' | cut -d/ -f1) >/dev/null" \
  && echo "rail 2 ping ok" || bad "rail 2 ping spark2 -> spark1 failed"
[ $rc = 0 ] && echo "PRECHECK OK" || echo "PRECHECK FAILED"
exit $rc
