# TensorFold TP2 v0.7.3 lane: DeepSeek-V4.1-Flash-1017 2.5 bpw on spark1 + spark2

> **RETIRED 2027-01-01: the weights and caches for this were deleted from both sparks.** Going back needs a re-download and a cache rebuild. Still used: `~/tf1017/v073/{engine-bin-v074,kit}`, by the 1214 lane (`../v1214/`).

**LIVE since 2026-10-28 18:35 UTC.** Replaced the v0.6.1 lane (`../`, LibertAI 2.9 bpw on engine branch
`deepseek-v41-zig`). The endpoint is the same: `spark.${LOCAL}:8000/v1`, served as `deepseek-v4.1-flash`, with the
alias `deepseek-v4-flash-0731`.

What changed for us:

| | v0.6.1 lane | v0.7.3 lane |
|---|---|---|
| Structured output (`response_format`, `guided_choice`/`guided_regex`, `tool_choice` required) | HTTP 400 | works (kit's grammar library) |
| Context / window | 256K | 1M / 2M (upstream's served shape) |
| Concurrent streams | 4 | 8 |
| Weight file per node | 106 GB | 93 GB |
| spark1 MemAvailable while serving | 2.4–3.6 GiB | ~15.9 GiB idle; 15.4 GiB at the lowest during a 600K prompt |
| Start to ready | 2–4 min | ~20 s |

Upstream caveat: tool-call turns lose the most quality at 2.5 bpw (upstream KL report). Gates passed here, but watch
Hermes tool use.

## Layout (both nodes, under `~/tf1017/`)

| path | what |
|---|---|
| `v073/lane/` | this dir, rsynced; `serve.sh start\|stop\|check\|print\|preflight` (run on spark1) |
| `v073/engine/`, `v073/engine-bin/` | bertholomus/TensorFold `deepseek-v41-zig-tp2` @ `a57deb9` + our 2 patches (branch `tp2-v073`), built; `rdma_gather.fatbin` = `zig-out/fatbin/dsv41_rdma.fatbin` |
| `v073/patches/` | `0001` served ring reads `TF_RDMA_GID_INDEX` (upstream hardcodes GID 5; ours is 3), `0001-server…` `TF_SEED_RANDOM`/`TF_TOP_K_MAX` (carried from v0.6.1, one conflict hunk resolved) |
| `v073/kit/` | kit-repo `v0.7.3` `kit/` + the 4 RoPE tables + 1017 `gate_bias_vl` (reused; sha-identical). `verify_kit.sh`: 367/367 |
| `v073/kit-repo/` | bertholomus/deepseek-v4.1-tensorfold-tp2-2xgb10 @ tag `v0.7.3` (the news app reads the tag from here) |
| `v073/model/` | small files of the quant + shard 41 (vision) + `serving-1017.safetensors` + `chat_template.jinja` |
| `v073/cache/` | `rank-cache/rank{0,1}of2-*.bin` + `dsv41_token_map.json` (spark2: `cache` → `cache-r1`) |
| `v073/pack/` (spark2) | the downloaded 2.5 bpw quant (172 GiB); only needed to rebuild the rank files |
| `engram/` | unchanged, shared with the v0.6.1 lane |

All inputs match upstream `results/served-v070/inputs.txt`: `serving-1017.safetensors` `d88fe41f…`,
`chat_template.jinja` `b581d19d…`, `rank0of2-993f2e3eefa9d95965c2.bin` (93,039,271,545 B),
`rank1of2-d3e682794d090d0f1480.bin` (93,039,698,730 B), token map `de40bcdd…`.

Repo files: `config.env` (our settings; homelab changes marked), `serve.sh`/`node_run.sh` (upstream v0.7.3; `serve.sh`
takes `GID` from `config.env`), `tensorfold-tp2.service`, `prep073.sh` (spark2 prep: serving_1017, rank files, model
dir, copy to spark1), `smoke.py` (alias, json_schema, json_object, guided_choice, forced tool, image),
`gates.py`/`long_check.py`/`serving_1017.py` (upstream tools).

## v0.7.4 (2026-11-04, in place in this dir)

Kit v0.7.4 (2026-11-02): one engine commit, upstream's copy of the `TF_SEED_RANDOM`/`TF_TOP_K_MAX` server change we
already carried (code byte-identical to our patch), plus upstream's new served shape. The weights, kit/ and serve.sh are unchanged, so
the rank files were not rebuilt.

- Engine: branch `tp2-v074` = `347fdcb` + our GID patch only, built by `build074.sh` into `v073/engine-bin-v074` (both nodes).
  `v073/engine-bin` (the v0.7.3 build) is untouched.
- `config.env`: `ENGINE_DIR` → `engine-bin-v074`; `STREAMS`/`ROUND_ROWS`/`PARALLEL` 8/16/8 → 16/32/16;
  `TF_DS_IDX_SPLIT` 1 → 8192. Backup on spark1: `lane/config.env.v073`.
- `kit-repo` checked out at `v0.7.4` (the news app reads the tag from it). The news probe now reads `ENGINE_DIR` from `config.env`.
- Rollback to v0.7.3: `cp config.env.v073 config.env` on spark1, `git -C ../kit-repo checkout v0.7.3`, restart the unit.

## Cutover record (2026-10-28)

- Gates: `smoke.py` 5/5; upstream `gates.py` 6/6 (models, chat, reasoning stream, tool call, drafted == serial, burst4).
- `long_check.py`: two 160K prompts, burst == solo 3/3, needles 2/2, cached re-ask ~1 s. Then 1M/2M: one 600K prompt,
  needle found, burst == solo, 268 s prefill, cached re-ask 2.4 s.
- Idle MemAvailable after dropping caches, before start: spark1 115.3 GiB, spark2 115.7 GiB. No earlyoom events.

Consumer changes made at cutover:
- Hindsight `HINDSIGHT_API_LLM_OPENAI_COMPATIBLE_JSON_MODE=true` (hermes compose).
- homelab-news `trend_intelligence.py` `response_format={"type": "json_object"}` restored.
- homelab-news `updates.py` probe reads the live lane from the unit's `WorkingDirectory` and tracks `deepseek-v41-zig-tp2`.
- Hermes `model.context_length` → 1048576 in `~/.hermes/config.yaml` + `profiles/fast/config.yaml`.
- OMP `~/.omp/agent/models.yml` `contextWindow` → 1048576.

Backups are `*.bak-20261028` next to each file.

## Rollback to the v0.6.1 lane (~3 min)

```bash
ssh nat@spark.${LOCAL} 'sudo cp ~/tf1017/tensorfold-tp2.service.v061 /etc/systemd/system/tensorfold-tp2.service && sudo systemctl daemon-reload && sudo systemctl restart tensorfold-tp2 && ~/tf1017/lane/serve.sh check'
```

Then revert the consumers, because v0.6.1 400s on `response_format` and serves 256K:
- Hindsight `JSON_MODE=false` + `./dc.sh up -d --force-recreate hindsight`.
- `git revert` the news `trend_intelligence.py` change.
- Hermes/OMP context back to 262144.

Every v0.6.1 file is untouched under `~/tf1017/{lane,engine-bin,kit,model,cache}`.

## Upgrading later

Kit releases can change the weights, engine branch and launch together (v0.7.0 did all four). Read the release notes and
`RUNNING.md`, keep the GID patch (check `zig/src/families/dsv41/model.zig` for `.gid_index = 5`), and rebuild the rank
files with `prep073.sh` only if the weights change.
