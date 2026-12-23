#!/bin/bash
# Downloads for the TensorFold TP2 lane, pinned revisions. Runs on spark2 (holds the pack); engram is rsynced to spark1 after.
set -euo pipefail
export HF_HUB_DISABLE_XET=1 HF_TOKEN=$(cat ~/.cache/huggingface/token)
HF="/home/nat/.local/bin/uvx --from huggingface_hub hf"
date -u; echo "== pack"
$HF download LibertAIDAI/DeepSeek-V4.1-Flash-1017-EXL3-2.9bpw --revision 0be63c3337efbb2a0061d5b8bb4006fa186d433f --local-dir ~/tf1017/pack
date -u; echo "== engram shards 47/48"
# 100 GB shards: HF refuses these over plain HTTP, xet required.
HF_HUB_DISABLE_XET=0 /home/nat/.local/bin/uvx --from huggingface_hub --with hf_xet hf download deepseek-ai/DeepSeek-V4.1-Flash-1017 --revision 1bae0e1088993b9b82de08f59de5be5a34e42170 model-00047-of-00048.safetensors model-00048-of-00048.safetensors --local-dir ~/tf1017/engram
date -u; echo DL_DONE
