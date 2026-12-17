# DeepSeek-V4.1-Flash-1214 on Mia's 2x DGX Spark recipe (LIVE since 2026-12-15)

Upstream recipe: `MiaAI-Lab/DeepSeek-V4.1-Flash-1214-2x-DGX-Sparks` (checkout `~/mia1214` on spark1, main @ `67f7fe4b` at cutover).
**v1.4.2 since 2026-12-17** (`e3eaf5b`, patches 0001-0093; image `…-61b951c4bf15`): content-keyed image rows in the prompt
cache (0088), image-aware prefill pieces + opt-in `SESSION_MARKS` (0090-0092, we keep the default 0), Codex hardening (0093).
After it: smoke 5/5, gates only `drafted_equals_serial` (expected), rank 0 worst serving point 4.37 GiB, idle ~5 GiB free/node.
Rollback: `git checkout 3f1096c` + restart (image `…-a602cf1f5f27` kept).
Previously **v1.4.1 since 2026-12-16** (`3f1096c`, patches 0001-0087; image `…-a602cf1f5f27`): adaptive prefill pieces + SSE pacer (0077-0078),
concurrency race and host-cache leak fixes (0079-0080), RoCE boot barrier (0083-0084). After it: smoke 5/5, 2x160K needles 2/2,
burst 135 s (was 119: smaller prefill pieces while another stream is active), cached re-ask 2.8 s, lowest MemAvailable
4.19 / 4.50 GiB, rank 0 worst serving point 4.25 GiB. spark-attic support is in but inactive (not installed; we already
shrank the display reservation). Rollback: `git checkout 67f7fe4b` and restart (the old image `…-9138fe74f19f` is kept).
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
| VISION_ON_WORKER | 0 | 0 | tried 1: spark2 hit the 2.0 GiB memguard floor during 2x160K |

## Operate (on spark1)
```bash
sudo systemctl restart dsv41-mia          # Type=simple; takes ~5.5 min to load. "active" != serving
journalctl -u dsv41-mia -f                # ready line: "[tensorfold] serving deepseek-v4.1-flash at ..."
python3 ~/tf1214/lane/smoke.py            # schema/json_object/choice/forced_tool/image, expect 5x PASS
tail ~/.cache/dsv41-tensorfold/logs/memguard.log
```

## Update (the news probe flags new commits on Mia's main)
```bash
cd ~/mia1214 && git fetch && git log --oneline HEAD..origin/main   # read CHANGELOG.md too
git pull --ff-only
sudo systemctl stop dsv41-mia && ./scripts/prepare.sh              # image rebuild only if patches/Dockerfile changed (~25 min)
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
