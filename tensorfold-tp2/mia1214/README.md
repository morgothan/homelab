# DeepSeek-V4.1-Flash-1214 on Mia's 2x DGX Spark recipe (LIVE since 2026-12-15)

Upstream recipe: `MiaAI-Lab/DeepSeek-V4.1-Flash-1214-2x-DGX-Sparks` (checkout `~/mia1214` on spark1, main @ `67f7fe4b` at cutover).
**v1.7.2 since 2027-01-01** (`308cad0`, patches 0001-0201; image `...-1f5d50cd95b3`, 25.2 GB; 32 min downtime, 5 of them a script bug, plus two ~3 min
restarts): tool-call fixes (0191 forced calls cut at `<`, 0192 structured output no longer blocks auto tool calls, 0196 malformed DSML recovery) and
`L2PF_X_MB=9`. Same settings = same speed as v1.7.0. Then **`PREFILL_FAST=1`** (0197-0201, bit-exact): prefill 8K 3283 -> 4093, 32K 3391 -> 4521,
128K 3049 -> 4444 tok/s (64K 3271 -> 4499 with vision on spark1); C=4 133 -> 136, decode 59 -> 62, long read beside a writer 20.8 -> 19.2 s, writer unchanged.
It replaces `PREFETCH_LATE` and `PF_ROUTER_SPLIT` (the launcher refuses the combination). `PREFILL_FAST=2` is lossy: not used. `PF_OVERLAP_DIRECT=0` guards
against upstream #395 (crash on prompts >= 1024 rows with KV_FP4 or 2.5bpw packs, neither is ours); drop it once #397 is merged.
**Vision moved to spark2** (`VISION_ON_WORKER=1`): with it on spark1 the 2x153K + vision + tools stress test fell to 2.24 GiB there (memguard floor 2.0);
now 4.86 / 3.52 GiB. spark1 also stopped falling under the 3.5 GiB graph floor (1000+ "under the memory floor" warnings a day before, 0 after).
First image after 60 s idle is slower (the sidecar unloads). Checks: smoke 5/5, vision_order 22/22, needles 2/2, unoffered calls 4/4, fleet-doctor PASS,
gates only `drafted_equals_serial`. Scripts and raw data: `~/upd172/` on spark1 (`round.sh <label> KEY=VAL...`, `checks.sh`).
Rollback: `sudo systemctl stop dsv41-mia && git checkout v1.7.0 && cp ~/upd172/local.sh.v170 scripts/local.sh && sudo systemctl start dsv41-mia`
(image `...-ee8598540662` kept; same prepared weights); `git switch main` before the next update.
Previously **v1.7.0 since 2026-12-31** (`a80ec72`, patches 0001-0190; image `…-ee8598540662`, 25.2 GB; 27 min downtime: base image pulled while
serving, then `BUILD_JOBS=16 ./scripts/prepare.sh`, 21 min): unoffered DSML tool calls are returned as `tool_calls` instead of raw markup (0136),
background NVMe session writes (0157-0158), bounded Engram I/O waits (0165, #295). The engine turns on `SESSION_ASYNC`, `L39_PRUNE`,
`PF_OVERLAP_DIRECT` and longer prediction copies itself. Opt-in knobs, A/B tested the same day: **on** `PREFETCH_LATE`, `GM_AHEAD`, `PF_ROUTER_SPLIT`
(prefill 3148 -> 3366 tok/s at 32K, long read beside a writer 24.1 -> 21.0 s) and `ENGRAM_X8` (~+3% at 4 streams, ~+9% writing beside a long read, +150 MiB/rank);
**off** `ENGRAM_ASYNC` (no gain with 1 or 2 lanes). With them, 2x160K + vision + tools at once: all correct, lowest MemAvailable 3.14 / 6.27 GiB.
A/B scripts: `~/upd170/round.sh <label> KEY=VAL...` (restart takes ~2.6 min when nothing has to be built). `SESSION_DISK_KEEP=all` in `local.sh`
because v1.7.0 otherwise `rm -rf`s older session-cache folders at start. Clean bench vs v1.6.1: 32K prefill 2947 -> 3180 tok/s, C=4 119 -> 127 tok/s,
decode ~57 (same). After it: smoke 5/5, vision_order 22/22, forced unoffered calls 4/4 parsed, gates only `drafted_equals_serial`, 2x160K needles 2/2
with MemAvailable never under 3.76 / 6.47 GiB, worst serving point 4.15 GiB (rank 0); MemAvailable 5.7 / 8.0 GiB right after start, 4.2 / 7.1 after the tests. Raw data: `~/upd170/` on spark1.
Previously **v1.6.1 since 2026-12-23** (`1035d44`, patches 0001-0135; image `…-84df67098562`, 25.1 GB; ~73 min downtime, first multi-stage
Docker build from cold cache): forced tool grammar `$ref`/`$defs` (0123), `tool_choice:none` strips DSML (0124), CUDA graph capture
survives a failed capture (0134-0135), session-restore crash fix (0119). All new knobs opt-in and left off. (Its advice against
vision on spark2 is superseded by v1.7.2.) After it: smoke 5/5,
gates only `drafted_equals_serial`, fleet-doctor PASS, worst serving point 4.34 (rank 0) / 6.03 GiB (rank 1), idle ~5.2 / 6.4 GiB.
Previously **v1.5.2 since 2026-12-20** (`f8a3630`, patches 0001-0118; image `…-d8a2bd6625aa`; ~41 min downtime): engine memory reclaim defaults
(`ENGINE_NCCL_TRIM`, `ENGINE_MALLOC_TUNING`, `ARENA=pack`, `EX_STACKS`, `STREAM_LAZY`, all active on both ranks), RoCE extended verbs (0111),
tool-call/DSML and image-cache fixes. After it: smoke 5/5, vision_order 22/22, fleet-doctor PASS, 195K needle correct cold and cached,
gates only `drafted_equals_serial` (expected), worst serving point 4.60 (rank 0) / 5.81 GiB (rank 1), idle ~5.4 / 6.7 GiB.
`MAX_TOKENS` now defaults to 262144 (was 32768) and we do not override it. `/health` still reports version 1.4.2: that is TensorFold's
API version, not the recipe's. Watch upstream issue #295 (open): lost RoCE send -> `PeerFailed` on 457K+ token prompts, seen on v1.5.0+;
untested idea if it hits us: `ROCE_EXT_VERBS=0` in `local.sh` + restart.
Previously **v1.4.2 since 2026-12-17** (`e3eaf5b`, patches 0001-0093; image `…-61b951c4bf15`): content-keyed image rows in the prompt
cache (0088), image-aware prefill pieces + opt-in `SESSION_MARKS` (0090-0092, we keep the default 0), Codex hardening (0093).
After it: smoke 5/5, gates only `drafted_equals_serial` (expected), rank 0 worst serving point 4.37 GiB, idle ~5 GiB free/node.
Older images (v1.5.2 and before) are gone from both nodes, so going back past v1.6.1 means a rebuild with `prepare.sh`.
Previously **v1.4.1 since 2026-12-16** (`3f1096c`, patches 0001-0087; image `…-a602cf1f5f27`): adaptive prefill pieces + SSE pacer (0077-0078),
concurrency race and host-cache leak fixes (0079-0080), RoCE boot barrier (0083-0084). After it: smoke 5/5, 2x160K needles 2/2,
burst 135 s (was 119: smaller prefill pieces while another stream is active), cached re-ask 2.8 s, lowest MemAvailable
4.19 / 4.50 GiB, rank 0 worst serving point 4.25 GiB. spark-attic support is in but inactive (not installed; we already
shrank the display reservation).
It builds `ashhart/TensorFold` @ `TF_REF` plus the recipe's patches into a Docker image (`tensorfold-dsv41:dsv41-mul1-tp2-<hash>`),
synced to spark2. Replaces the bertholomus-fork v0.7.4 kit lanes (`../v1214/`, `../v073/`), which are kept as rollback.

Weights: `Mia-AiLab/DeepSeek-V4.1-Flash-1214-EXL3-v3-2.9bpw` @ `8aa45ea4` (mul1, 2.92 bpw) in `~/models/mia1214` on both nodes
(spark2's copy is hardlinked from `~/tf1214/pack`, minus our overlay and serving-1017 files). Mia's engine loads the 16-bit
projections natively, so no nixlab overlay. Engram: packed per rank into `~/.cache/dsv41-tensorfold/engram-1589ebaa-r{0,1}`.

## Files here
- `local.sh` — homelab settings, copied to `~/mia1214/scripts/local.sh` (the live copy has spark2's CX7 IP in `FABRIC_PEER`).
- `dsv41-mia.service` — system unit on spark1 (User=nat, FOREGROUND=1, PREPARE=0). Extra args after `start.sh` go to
  `serve`: `--alias deepseek-v4-flash-0731 --top-k 20`.
- `gpu-clock-lock.service` — system unit on **both** nodes: `nvidia-smi -lgc 0,2400` at boot (Mia's "matched GPU clocks"
  requirement; Mia uses 2200). Stopping it runs `-rgc`. Bench 2026-12-15/16 (clean runs): 2400 holds 2373/2371 MHz,
  matches unlocked speed (32K prefill 3033 vs 3057 tok/s, decode ~54, C=4 122 tok/s) at 51 W vs 64 W; 2200 was ~4% slower
  prefill at ~44 W. Raw data: `~/clockbench/` on spark1.

## Homelab deviations from Mia's defaults
| setting | ours | Mia | why |
|---|---|---|---|
| PORT / SERVED_NAME | 8000 / deepseek-v4.1-flash + alias 0731 | 8888 / DeepSeek-V4.1-Flash-1214 | no consumer changes |
| THINKING | 0 | 1 | homelab default; clients opt in |
| POOL_TOKENS | 1572864 | 1572864 (was 2097152 at cutover) | 2M did not fit on our nodes |
| VISION_ON_WORKER | 1 | 0 | `PREFILL_FAST` left spark1 too short with vision there (2026-12-15 it was the other way round; spark2 has ~4 GiB more now) |
| PREFILL_FAST | 1 | 0 | prefill +26-46%, same output |

## Operate (on spark1)
```bash
sudo systemctl restart dsv41-mia          # Type=simple; takes ~5.5 min to load. "active" != serving
journalctl -u dsv41-mia -f                # ready line: "[tensorfold] serving deepseek-v4.1-flash at ..."
python3 ~/tf1214/lane/smoke.py            # schema/json_object/choice/forced_tool/image, expect 5x PASS
tail ~/.cache/dsv41-tensorfold/logs/memguard.log
```

## Update (the news probe flags new commits on Mia's main)
```bash
cd ~/mia1214 && git fetch --tags && git log --oneline HEAD..origin/main   # read CHANGELOG.md too, and diff scripts/config.sh for new defaults
docker pull nvcr.io/nvidia/pytorch:26.07-py3   # BASE_IMAGE in scripts/config.sh; if missing, pull while still serving
sudo systemctl stop dsv41-mia              # stop BEFORE building: too little free memory beside the model
git merge --ff-only <tag>                  # e.g. v1.5.2; pins what you reviewed
BUILD_JOBS=16 ./scripts/prepare.sh         # run in tmux; needed by hand (the unit sets PREPARE=0); wait for "Preparation complete!"
sudo systemctl start dsv41-mia                                      # then smoke.py + gates.py --model deepseek-v4.1-flash
```
If a new default would change our deviations above, `local.sh` wins; re-check memory after big changes
(`kv: rank N: ... worst serving point X GiB` in the journal must stay above 2.0).

## Known behaviour
- Greedy (T=0) output is not run-to-run deterministic (EXPERT_TOPP=0.85, drafts), so gates.py's `drafted_equals_serial`
  and long_check's burst==solo are not meaningful here. Needles, smoke and tool gates are.
- 4 concurrent streams (was 8 on the old lane); extra requests queue.

## Rollback (~1 min to start, ~2 min to load): the 1214 v0.7.4 lane
```bash
sudo systemctl disable --now dsv41-mia
sudo cp ~/tf1214/lane/tensorfold-tp2.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now tensorfold-tp2 && ~/tf1214/lane/serve.sh check
```
