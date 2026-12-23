#!/bin/bash
# prep-inputs.sh (run ON spark2, after prep-build.sh and dl.sh): both ranks' weight files ("rank caches", ~106 GB each)
# and the Engram token map, CPU only. Then rank 0's cache + the token map go to spark1 over CX7 rail 1.
# Runs in a memory-capped user scope at idle priority so it can run while vLLM is serving.
set -euo pipefail
B=/home/nat/tf1017
cd $B
for r in 0 1; do
  if ls cache-r$r/rank-cache/rank${r}of2-*.bin >/dev/null 2>&1; then echo "rank $r cache exists, skipping"; continue; fi
  echo "== rank $r $(date -u +%T)"
  systemd-run --user --scope -q -p MemoryHigh=8G nice -n 19 ionice -c 3 \
    $B/engine-bin/node_inputs.sh $B/pack $B/cache-r$r $r 2
done
# spark2 serves rank 1: its cache dir is cache-r1. spark1 gets rank 0's.
ln -sfn cache-r1 cache
H1=$(ssh -n -o BatchMode=yes nat@spark.${LOCAL} ip -4 -o addr show dev enp1s0f0np0 | awk '{print $4}' | cut -d/ -f1)
rsync -a --info=progress2 --bwlimit=800M --rsync-path="systemd-run --user --scope -q -p MemoryHigh=4G rsync" cache-r0/ nat@$H1:$B/cache/
ls -la cache/rank-cache cache/dsv41_token_map.json
echo INPUTS_DONE
