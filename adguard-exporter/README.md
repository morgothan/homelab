# adguard-exporter (local build)

Pinned build of [henrywhitaker3/adguard-exporter](https://github.com/henrywhitaker3/adguard-exporter)
`v1.2.1` with one bug fix. Drop the fork once upstream ships a release that
contains it.

## Bug

`internal/worker/worker.go` keeps a per-server version cache (`versions`) and,
on a version change, calls `metrics.Running.Reset()`. `Running` is a single
`GaugeVec` shared by every configured server, so the reset deletes all servers'
`adguard_running` series. The cached version is never updated after the first
fetch, so after an AdGuard Home upgrade every 15s collection tick resets again —
whichever goroutine writes last is the only series left. Result: `adguard_running`
appears for one server per tick and randomly disappears for the others.

That is not a real outage. It breaks anything querying the metric, notably the
Grafana rules `Primary DNS Down` (`adguard_running{server="http://dns.${LOCAL}"}`)
and `Secondary DNS Down` (`...dns2.${LOCAL}`) with `NoData → Alerting`, which
flap every time the instant query lands in a gap.

## Fix

`worker.patch`:

- `metrics.Running.DeleteLabelValues(url, oldVersion)` instead of the global
  `Reset()` — only the upgraded server's stale series is dropped.
- Store the new version in the cache, so the reset does not repeat each tick.
- Guard `versions` with a mutex (concurrent collectors write the map).

## Usage

`docker-compose.yml` builds this directory (`image: adguard-exporter:local`,
`pull_policy: never`). Rebuild after editing the patch:

```bash
./dc.sh build adguard-exporter && ./dc.sh up -d adguard-exporter
```
