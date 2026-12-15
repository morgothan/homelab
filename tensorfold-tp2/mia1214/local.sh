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
VISION_ON_WORKER=0   # back on the head: spark2 idled at 2.6 GiB and hit the 2.0 floor with vision there (2x160K, 2026-12-15)
POOL_TOKENS=1572864   # 1.5M shared (384x4096). 2M did not fit: worst point rank0 1.74 (vision local) / rank1 <2.0 (vision there), floor 2.0
