# TensorFold TP2 lane: DeepSeek-V4.1-Flash-1017 on spark1 + spark2

> **RETIRED 2027-01-01: the weights and caches for this were deleted from both sparks.** Going back needs a re-download and a cache rebuild.

> **SUPERSEDED 2026-10-28** by the v0.7.3 lane in [`v073/`](v073/README.md) (2.5 bpw quant, structured output, 1M context, 8 streams). This file documents the v0.6.1 lane, which is now the rollback path.

A **trial replacement** for the live vLLM/sparkrun backend (`sparkrun-deepseek`, DeepSeek V4 Flash 0731). It serves
DeepSeek-V4.1-Flash-1017 (LibertAI EXL3 2.9 bpw) on the TensorFold native engine (Zig), tensor-parallel over both
DGX Sparks, on the same endpoint `spark.${LOCAL}:8000/v1`.

**Status: LIVE and permanent since 2026-10-22.** Cut over 2026-10-21 ~19:10 UTC, then soaked for 24 h, including a
deliberate heavy load test on 10-22 (peak 380 req/h and 5.6M prompt tokens/h, a 29-deep queue). Results: no crash or restart,
spark1 MemAvailable floor flat at 2.4–2.7 GiB, no GPU out-of-memory messages after the startup gates. Runs as `tensorfold-tp2.service`
on spark1; `sparkrun-deepseek` is disabled. Known costs: 4 streams (bursts queue; p95 TTFT 3–4 min at peak),
256K context (vLLM had 1M), no structured output (`response_format` → 400; consumers worked around it, see below).

The upstream reference is tonyd2wild/DeepSeek-V4.1-Flash-vLLM-DGX-Spark, `runs/2026-10-18-1017-tensorfold-tp2` @ `9fa230d`.
It was measured once, for ~30 min, on 2026-10-19: 73 tok/s at 1 user, 136 tok/s aggregate at 4, 1M needle found, eval 97.1,
6.7 GiB left on the head node.

> Repo copies write the LAN domain as `${LOCAL}`; the live copies on spark1 use the real name.

## Why this is a trial, not a swap (decision record, 2026-10-21)

- **Memory.** The engine takes ~105 GiB per node at startup and admits itself only if `MemAvailable - 12.2 GiB reserve`
  fits the weights. Idle MemAvailable is ~117.3 GiB (spark1) / ~117.0 (spark2), measured during the 10-20 outage.
  The 1 GiB `vm.min_free_kbytes` set on 10-21 makes it read ~1.5 GiB lower, but the engine still passes its own check.
  Expected MemAvailable while serving: ~5.3 GiB on spark1 at 1M context; more at the 256K trial setting.
  - earlyoom was `-m 2 -s 80`, which never fires: swap stays ~96% free. Since 10-22 both nodes run `-m 1 -s 100` with
    `tensorfold-native|tf-dsv41-lanes` first in `--prefer`, so it SIGTERMs the engine below ~1.2 GiB regardless of swap.
    The backup is `/etc/default/earlyoom.bak-20261022`.
  - The intended failure mode is that earlyoom kills the engine, not a 09-10-style host halt. Never triggered yet.
- **Concurrency.** 4 request streams, versus vLLM's 12. Our 7-day concurrency is p90 2 and p99 5, so bursts will queue.
- **Structured output is unverified on this engine.** The native Zig build has no xgrammar. It parses `response_format`,
  but whether DSv41 enforces, rejects or ignores it is unknown. **Hindsight depends on `json_schema`**, so this is a
  go/no-go gate.
- **Metrics change.** `/metrics` exposes `tensorfold:*` names, not `vllm:*`, so the vLLM Grafana dashboard and alerts go blank during the trial.
- **Stop strings** are checked inside reasoning too. That is the bug our vLLM Patch 5 fixes, and it only matters with thinking on (default off).

## What is where

The repo dir (`/home/nat/docker/tensorfold-tp2/`) is rsynced to `~/tf1017/lane/` on both sparks. Everything runtime lives under
`/home/nat/tf1017/` on each node. Not `/var/tmp`: systemd-tmpfiles ages that out.

| path (both nodes unless noted) | what | size |
|---|---|---|
| `pack/` (spark2 only) | `LibertAIDAI/DeepSeek-V4.1-Flash-1017-EXL3-2.9bpw` @ `0be63c33…` | 196 GiB |
| `engram/` | `deepseek-ai/DeepSeek-V4.1-Flash-1017` @ `1bae0e10…` shards 47 + 48 (Engram tables, read from disk at runtime) | 203 GB |
| `cache/rank-cache/rank{0,1}of2-*.bin`, `cache/dsv41_token_map.json` | each node's weight file (spark1 = rank 0, spark2 = rank 1) + token map. On spark2 `cache` → `cache-r1`; `cache-r0` there can be deleted after the copy | 106 GB |
| `model/` | runtime model dir: pack config, tokenizer, index, `exl3_k_map.json`, `quantization_config.json`, `encoding/`, pack shard 43 (vision), `chat_template.jinja` (ours) | ~3.5 GB |
| `kit/` | bertholomus/deepseek-v4.1-tensorfold-tp2-2xgb10 **v0.6.1** `kit/`, plus 4 RoPE tables from the HF mirror @ `4996441a…` (sha-checked vs `rope.json`), plus the 1017 `vision/gate_bias_vl.safetensors` (sha `4745da4b…`) | ~0.7 GB |
| `engine-bin/` | built `tensorfold-native`, `tf-dsv41-lanes`, `tf-dsv41-rank-cache`, `node_inputs.sh`, `make_token_map.py` | small |
| `engine/`, `zig-aarch64-linux-0.17.0/`, `zigcache/` (spark1) | bertholomus/TensorFold `deepseek-v41-zig` @ `3ff3b2a` + `patches/0001-0003` (git am), branch `tp2-lane` | — |
| `logs/` | `dl.log`, `pull.log`, `build.log` (spark1), `chain.log` / `inputs.log` / `assemble.log` (spark2), `tp2-lane.log` (serving) | — |

Repo files:
- `config.env`: lane settings. Rank 0 = spark1, `CONTEXT=262144` for the trial, `--alias deepseek-v4-flash-0731` so consumers need no change, GID index 3.
- `serve.sh`, `node_run.sh`: upstream launcher (Apache-2.0), unchanged except the config path. Run `serve.sh start|stop|check|print` on spark1.
- `precheck.sh`: refuses to start unless vLLM is stopped, `:8000` is free, every file is present, and MemAvailable is ≥ 108 GiB on both nodes.
- `dl.sh`, `prep-build.sh`, `prep-inputs.sh`, `prep-assemble.sh`, `prep-chain.sh`: the prep pipeline (below).
- `tools/make_bias_vl_remote.py`: the 1017 bias via HTTP range reads; avoids downloading 43 × 5 GB shards.
- `tools/sanity.py`, `tools/concurrent_check.py`, `tools/long_check.py`: upstream gates.
- `patches/`, `chat_template.jinja`: vendored from upstream.

Network facts (checked 2026-10-21):
- Rail 1 is `enp1s0f0np0` / HCA `rocep1s0f0`, on its own /24 (netplan `/etc/netplan/40-cx7.yaml`).
- Rail 2 is `enP2p1s0f0np0` / `roceP2p1s0f0`, on a second /24.
- Both rails are netplan-permanent, so upstream's `rail2.sh` is not needed.
- GID index 3 = RoCE v2 / IPv4 on both rails on both nodes.

## Prep (started 2026-10-21, runs unattended)

Everything in prep is memory-capped so it can run while vLLM serves:
- Downloads run in a user scope with `MemoryHigh=6G`.
- The build container is limited to `--memory 10g`.
- Rank-cache writing runs at `MemoryHigh=8G`, idle I/O priority.
- rsync to spark1 goes over rail 1 at `--bwlimit=800M`, with the receiver capped at `MemoryHigh=4G`.

| step | where | how it was started | done when |
|---|---|---|---|
| 1. image pull `nvcr.io/nvidia/pytorch:26.07-py3` | both | detached `docker pull` | `docker image inspect` succeeds |
| 2. downloads (`dl.sh`) | spark2 | detached, `logs/dl.log` | `DL_DONE` in `dl.log` |
| 3. engine build (`prep-build.sh`) | spark1 | detached, waits for step 1, `logs/build.log`; copies `engine-bin/` to spark2 | `BUILD_DONE` in `build.log` |
| 4. rank caches + token map (`prep-inputs.sh`), then model dir + kit + engram to spark1 (`prep-assemble.sh`) | spark2 | `prep-chain.sh`, detached; waits for steps 2 + 3 | `PREP_DONE` in `logs/chain.log` |

Check progress:
```bash
ssh nat@spark2.${LOCAL} 'tail -c 300 ~/tf1017/logs/dl.log; echo; du -sh ~/tf1017/pack ~/tf1017/engram; cat ~/tf1017/logs/chain.log'
ssh nat@spark.${LOCAL} 'tail -5 ~/tf1017/logs/build.log; du -sh ~/tf1017/{engram,cache,model,kit} 2>/dev/null'
```

If a step failed:
- Each script can be re-run and skips work already done.
- `hf download` resumes partial downloads.
- To restart the chain: `setsid nohup ~/tf1017/lane/prep-chain.sh > ~/tf1017/logs/chain.log 2>&1 < /dev/null &` on spark2.
- **Do not** use `rm -rf` outside `~/tf1017` (see CLAUDE.md guardrails).

Prep is complete when `PREP_DONE` appears in spark2's `chain.log` and both nodes have `engram/` (2 files), `model/`, `kit/`, `engine-bin/`,
and `cache/rank-cache/` holding exactly one `.bin` of the right rank. `precheck.sh` checks all of this, apart from MemAvailable,
which only passes once vLLM is stopped.

## Cutover (trial), run from spark1

Pick a quiet window. Hermes, Hindsight and lab-monitor get errors for about 5 minutes.

```bash
ssh nat@spark.${LOCAL}
cd ~/tf1017/lane
# 0. Record the vLLM baseline to compare against, and make sure the repo copy is current.
free -g; cat /proc/meminfo | grep -E 'MemAvailable|SwapFree'
# 1. Stop vLLM (outage starts). The 0731 weights stay cached, so rollback is just a restart.
sudo systemctl stop sparkrun-deepseek
sparkrun status            # expect no containers on either node; if any linger: sparkrun stop <job>
sync; sudo sh -c 'echo 3 > /proc/sys/vm/drop_caches'; ssh nat@spark2.${LOCAL} "sync; sudo sh -c 'echo 3 > /proc/sys/vm/drop_caches'"
# 2. Precheck (needs MemAvailable >= 108 GiB on both nodes).
./precheck.sh
# 3. Start: rank 1 (spark2) first, then rank 0. Waits for /v1/models and a 4-token chat.
./serve.sh start           # load ~30 s; ready in 2-4 min. Log: ~/tf1017/logs/tp2-lane.log on each node
grep -E "model .* GiB|serving|gid_index" ~/tf1017/logs/tp2-lane.log
```
If start fails: save both nodes' `tp2-lane.log`, run `./serve.sh stop`, then roll back (below). Don't retry blindly.

### Gates (all must pass; any FAIL means roll back)

```bash
U=http://127.0.0.1:8000
python3 tools/sanity.py $U                     # chat, alias deepseek-v4-flash-0731, tool call + round trip, thinking, image
python3 tools/concurrent_check.py $U           # concurrent output == solo output
# GO/NO-GO for Hindsight: does json_schema get enforced?
curl -s $U/v1/chat/completions -H 'Content-Type: application/json' -d '{"model":"deepseek-v4-flash-0731",
 "messages":[{"role":"user","content":"Give me two facts about Paris."}],"max_tokens":300,
 "response_format":{"type":"json_schema","json_schema":{"name":"facts","schema":{"type":"object",
 "properties":{"facts":{"type":"array","items":{"type":"string"}}},"required":["facts"],"additionalProperties":false}}}}' | python3 -m json.tool
#   PASS = content parses as JSON with exactly the "facts" key. A 400, or prose instead of JSON = NO-GO for Hindsight.
python3 tools/long_check.py $U 131073          # one long needle (~1 min); skip the bigger lengths on a live system
# Real consumers, still on the old model name via the alias:
ssh nat@hermes.${LOCAL} 'cd ~/docker && ./dc.sh logs --since 10m hindsight | grep -iE "error|fail|json" | tail'   # after some Hermes chat traffic
```

### Soak (24 h) and abort rules

Watch MemAvailable on both nodes. Node Exporter Full dashboard, or:
```bash
watch -n 30 "for h in spark.${LOCAL} spark2.${LOCAL}; do ssh -o ControlPath=none \$h \"hostname; grep -E 'MemAvailable|SwapFree' /proc/meminfo; journalctl -u earlyoom --since -1h | grep -ci kill\"; done"
```
Roll back immediately if any of these happen:
- MemAvailable stays below **4 GiB** on either node;
- earlyoom kills anything;
- an engine crash;
- Hindsight JSON errors;
- tool-call failures in Hermes.

## Rollback (about 3 min)

```bash
ssh nat@spark.${LOCAL} 'sudo systemctl disable --now tensorfold-tp2 && sudo systemctl enable --now sparkrun-deepseek'
# watch: journalctl -u sparkrun-deepseek -f   then   curl -s http://spark.${LOCAL}:8000/v1/models
```
Consumers kept the 0731 name (the alias), so they need no model-name revert. Optionally revert the context pins:
Hermes `model.context_length` in both configs and OMP `models.yml` (back to 1048576/131072). The JSON workarounds
(news `trend_intelligence.py` and Hindsight `JSON_MODE=false`) are harmless on vLLM.

## Running it

- `sudo systemctl start|stop|restart tensorfold-tp2` on spark1 drives both ranks (`serve.sh` over ssh). The unit is in
  this dir: `tensorfold-tp2.service`. Its ExecStartPre waits up to 10 min for the CX7 rail and spark2's docker, for when both boxes boot together.
- Oneshot: a crash after startup leaves the unit `active` with no engine. Check with `serve.sh check`,
  or the **TensorFold TP2** Grafana dashboard (`grafana/dashboards/vllm/tensorfold-tp2.json`, which includes MemAvailable for both nodes).
- `Conflicts=sparkrun-deepseek.service`: starting either stops the other.

## Leftovers (optional)

1. **Consumer model-name swap** (CLAUDE.md "On model swap") to drop the `deepseek-v4-flash-0731` alias. Cosmetic.
2. **`CONTEXT=1048576`** costs ~3.4 GB more per node; spark1's floor is 2.4 GiB, so it doesn't fit today.
3. **Reclaim disk:** `pack/` and `cache-r0/` on spark2 (~300 GB) are only needed to rebuild the rank caches.
4. **vLLM alerts/dashboard** in Grafana still query `vllm:*`; they stay blank until a rollback.

## Provenance

| piece | pin |
|---|---|
| engine | github.com/bertholomus/TensorFold `deepseek-v41-zig` @ `3ff3b2a` + tonyd2wild patches 0001-0003 (Apache-2.0) |
| kit | github.com/bertholomus/deepseek-v4.1-tensorfold-tp2-2xgb10 tag `v0.6.1`; RoPE tables from HF `bertholomus/DeepSeek-V4.1-Flash-TensorFold-TP2-2xGB10` @ `4996441a82d95b9a7853b01a1255e1dafc926387` |
| weights | HF `LibertAIDAI/DeepSeek-V4.1-Flash-1017-EXL3-2.9bpw` @ `0be63c3337efbb2a0061d5b8bb4006fa186d433f` (MIT) |
| Engram + bias | HF `deepseek-ai/DeepSeek-V4.1-Flash-1017` @ `1bae0e1088993b9b82de08f59de5be5a34e42170` (MIT) |
| launch scripts, gates, chat template | github.com/tonyd2wild/DeepSeek-V4.1-Flash-vLLM-DGX-Spark @ `9fa230d` |
| image | `nvcr.io/nvidia/pytorch:26.07-py3` (CUDA 13.3), Zig 0.17.0 (sha256 `9e8d1166…`) |
