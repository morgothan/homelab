# homelab copy of ~/mia1214/scripts/local.sh on spark1 (the live file sets FABRIC_PEER to spark2's CX7 rail-1 IPv4).
WORKER=nat@spark2.${LOCAL}
FABRIC_PEER=<spark2 CX7 rail-1 IPv4>
MODEL_DIR=$HOME/models/mia1214    # Mia-AiLab/DeepSeek-V4.1-Flash-1214-EXL3-v3-2.9bpw @8aa45ea4 (weights unchanged since)
WORKER_MODEL_DIR=/home/nat/models/mia1214
HF_CACHE=$HOME/.cache/huggingface

# Same endpoint + name consumers already use.
PORT=8000
SERVED_NAME=deepseek-v4.1-flash
THINKING=0                        # homelab default since the vLLM days; clients opt in per request
VISION_ON_WORKER=1   # on spark2 since 2027-01-01 (v1.7.2): PREFILL_FAST left spark1 at 2.24 GiB in the stress test with vision local; 4.86 / 3.52 GiB with it there. Unloads after 60 s idle
POOL_TOKENS=1572864   # 1.5M shared (384x4096). 2M did not fit: worst point rank0 1.74 (vision local) / rank1 <2.0 (vision there), floor 2.0

# DSML delimiter-slip mitigation (upstream #311): lower sampling for long tool-heavy sessions.
TEMPERATURE=0.6
TOP_P=0.95

# v1.7.0 deletes older session-cache folders at start by default; keep them, prune by hand.
SESSION_DISK_KEEP=all

# Speed knobs, same output bits (A/B 2026-12-31 ~/upd170, 2027-01-01 ~/upd172).
PREFILL_FAST=1         # v1.7.2: prefill +26% (8K) to +46% (128K). 2 is lossy. Refuses to start with PREFETCH_LATE=1 or PF_ROUTER_SPLIT=1
PREFETCH_LATE=0        # replaced by PREFILL_FAST
PF_ROUTER_SPLIT=0      # replaced by PREFILL_FAST
PF_OVERLAP_DIRECT=0    # rules out upstream #395 (PREFILL_FAST crash); drop when #397 is merged
GM_AHEAD=1
ENGRAM_X8=1            # +150 MiB/rank; ~+3% at 4 streams, ~+9% writing beside a long read
