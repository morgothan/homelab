# TensorFold TP2: DeepSeek-V4.1-Flash-1214 (Mia-AiLab EXL3 2.9 bpw) on spark1 + spark2. SUPERSEDED 2026-12-15 (was live 12-14 23:43 UTC → 12-15)

> Replaced by Mia's own recipe (`../mia1214/README.md`, unit `dsv41-mia`). This lane is the first rollback; its unit
> `tensorfold-tp2` is disabled but installed.

Same engine as the v0.7.4 lane (`~/tf1017/v073/engine-bin-v074`, with our GID-3 patch), same kit, same endpoint and
served names (`deepseek-v4.1-flash` + alias `deepseek-v4-flash-0731`), so no consumer changes.

## Why this works without engine changes
- 1214's `config.json` and `tokenizer.json` are identical to 1017's. Only the weights changed.
- DeepSeek's `encoding/tests` vectors are byte-identical between 1017 and 1214, so our validated 1017
  `chat_template.jinja` renders the same prompts. 1214 changes how control tokens are tokenized; our
  `TENSORFOLD_PLAIN_SPECIALS=1` keeps special-token text in user content as plain text. *Correction (12-15):* 1214 also keeps
  the 8 grounding markers (`<｜ref｜>`, `<｜box｜>`, `<｜point｜>`, `<｜polygon｜>` + closers) special in assistant content, reasoning
  and tool args (Mia's patch 0073); this lane masks them as text. Only matters for replayed vision-grounding output.
- The `ffn.gate.bias_vl` image bias (all 43 tensors) is byte-identical to 1017's, so the kit is reused as-is.
- The Engram shards 47/48 **did** change (different sha256), so 1214's are downloaded.
- Mia's pack uses the `mul1` codebook (our dsv41 kernels refuse `mcg`, see `zig/src/families/dsv41/config.zig`), keeps
  the vision tower and DSpark MTP drafter, and has the same tensor names the lane reads (`serving_1017.py` runs
  unchanged on it).
- Not usable: BobClawblaw's 2.5 bpw quant (`mcg` codebook, built for Metal) and the NVFP4/GGUF packs (wrong format).

- **The one gap:** Mia keeps 13 small projections in 16 bits (`attn.compressor.wkv`/`wgate`, `attn.indexer.wk`,
  `engram.wkv` on layers 1/2/8/14/20), but the v0.7.4 weight planner only takes them as EXL3 (`plan.zig` `b.exl3`;
  the writer fails with `layers.1.engram.wkv|...|tr: MissingTensor`). All 15 of their source tensors differ from 1017.
  `overlay_1214.py` range-reads their EXL3 forms (189 MB) from `nixlab/DeepSeek-V4.1-Flash-1214-EXL3-2.9bpw` @ `307f7d7c`
  (exllamav3 1.7.4, mul1, built for TensorFold TP2) into `PACK/zz-exl3-overlay.safetensors`. It sorts last, so its tensors win.

## Inputs (pinned)
| what | where (spark2 download) |
|---|---|
| `Mia-AiLab/DeepSeek-V4.1-Flash-1214-EXL3-v3-2.9bpw` @ `8aa45ea4` (198 GiB, 41 shards) | `~/tf1214/pack` |
| `deepseek-ai/DeepSeek-V4.1-Flash-1214` @ `1589ebaa` shards 47 + 48 + index | `~/tf1214/engram` |

## Layout (both nodes, `~/tf1214/`)
`lane/` (this dir: `config.env`, plus `serve.sh` etc. copied unchanged from the v0.7.4 lane), `model/`, `cache/`
(spark2: `cache` -> `cache-r1`), `engram/`. Engine and kit stay under `~/tf1017/v073/`.

## Memory
2.9 bpw costs about 10 GiB more per node than 2.5 bpw. To compensate, `config.env` drops to the v0.7.3 shape: window 2M -> 1M,
16 -> 8 streams, prompt cache 2 -> 1 GiB (context stays 1M). The trial targets at least 5 GiB MemAvailable on spark1
at idle (the v0.6.1 2.9 bpw lane soaked fine at 2.4-3.6). earlyoom stays `-m 1 -s 100` with the engine preferred.

## Steps
1. spark2: `~/dl1214.sh`/`~/dlpack.sh` downloads, then `~/tf1214/lane/prep1214.sh`. The rank files are built
   memory-capped while the old lane still serves.
2. spark1: back up the unit, `sudo cp ~/tf1214/lane/tensorfold-tp2.service /etc/systemd/system/`, `daemon-reload`,
   `restart tensorfold-tp2`, then `~/tf1214/lane/serve.sh check`, `smoke.py`, `gates.py`, and a `long_check.py` 160K pass while
   watching MemAvailable on both nodes.

## Cutover results (2026-12-14)
- Weight files are 107.0 GB per rank (vs 93.0 for 1017 2.5 bpw); the engine reports `model 105.56 GiB`. Loaded in 23.5 s.
- `serve.sh check` ok; `smoke.py` (schema, json_object, choice, forced_tool, image) all PASS; `gates.py` ok, none failed.
- `long_check.py --lengths 160000,160000`: needles 2/2, burst == solo 3/3, drafted == serial, cached re-ask 1.5 s, burst 134 s.
- 3 parallel `get_weather` calls in one turn; thinking mode works; decode ~60 tok/s on code, 1 stream.
- MemAvailable: spark1 4.25 GiB just after start, 2.9 a few minutes later, 3.1 at the lowest during 2x160K; spark2 ~5-6 GiB.
  No earlyoom actions (its floor is ~1.2 GiB). If spark1 trends lower, take WINDOW/CONTEXT to 524288.

## Headroom changes (2026-12-15 ~00:20 UTC)
- UEFI display reservation 2 GB -> 0.5 GB on both nodes (needs firmware OTA2610+; ours is BIOS 5.36_0ACUM028), set from Linux per
  NVIDIA's DGX Spark porting guide (optimization page), then a reboot. MemTotal 121.7 -> 123.2 GiB on each node.
  `printf '\x07\x00\x00\x00\x01' | sudo tee /sys/firmware/efi/efivars/NvidiaDispFrmSizeRequest-284e19b9-235f-4aab-ae4c-190456d1bd76`
  (after `chattr -i`; codes 0 Auto, 1 0.5 GB, 2 1 GB, 3 2 GB, 5 4 GB). Check with `od -An -tx1` on `NvidiaDispFrmStatus-<same GUID>`.
  Back to 2 GB: write `\x03` and reboot.
- `--prompt-cache-gib` 1 -> 0.5, then back to 1 (Loki: the old lane filled its 2 GiB, 319 states, 68% hits, 1505 evicted over 3 days; the cache fills lazily). Streams stay at 8: 6 streams means 12 rows a round, which the kit's AOT records (multiples of 16) don't cover.
- `portainer-agent` stopped with `--restart=no` on both sparks (not needed; `./dc.sh up -d` there would bring it back). `dozzle-agent` was stopped too, then restored the same night (`--restart=always`) for live logs.
- 2x160K re-run: lowest MemAvailable spark1 4.76 GiB (was 3.1), spark2 7.0 GiB (was 5.0); needles 2/2, burst == solo.

## Rollback to the 1017 lane: no longer possible (weights deleted 2027-01-01)
```bash
ssh nat@spark.${LOCAL} 'sudo cp ~/tf1017/tensorfold-tp2.service.v074 /etc/systemd/system/tensorfold-tp2.service && sudo systemctl daemon-reload && sudo systemctl restart tensorfold-tp2 && ~/tf1017/v073/lane/serve.sh check'
```
