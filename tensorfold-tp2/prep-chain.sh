#!/bin/bash
# prep-chain.sh (run ON spark2, detached): waits for dl.sh to finish and for prep-build.sh (spark1) to deliver
# engine-bin, then runs prep-inputs.sh and prep-assemble.sh. Logs to ~/tf1017/logs/{inputs,assemble}.log.
# Launch: setsid nohup ~/tf1017/lane/prep-chain.sh > ~/tf1017/logs/chain.log 2>&1 < /dev/null &
B=/home/nat/tf1017
until grep -q DL_DONE $B/logs/dl.log 2>/dev/null && [ -x $B/engine-bin/tf-dsv41-rank-cache ]; do
  grep -q DL_DONE $B/logs/dl.log 2>/dev/null || pgrep -f lane/dl.sh >/dev/null || { echo "DL FAILED, see dl.log"; exit 1; }
  sleep 60
done
echo "inputs start $(date -u)"
$B/lane/prep-inputs.sh > $B/logs/inputs.log 2>&1 || { echo "INPUTS FAILED, see inputs.log"; exit 1; }
echo "assemble start $(date -u)"
$B/lane/prep-assemble.sh > $B/logs/assemble.log 2>&1 || { echo "ASSEMBLE FAILED, see assemble.log"; exit 1; }
echo "PREP_DONE $(date -u)"
