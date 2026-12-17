# spark-metrics

Lightweight node_exporter textfile collector for DGX Spark hardware telemetry on
the two DGX Sparks.

## What it exports

| File | Metrics |
|---|---|
| `spark_gpu.prom` | `spark_gpu_info`, temperature, utilization ratio, power draw, SM clock current/max, throttle reasons (`thermal`/`power`/`hw`), compute-apps memory by process name |
| `spark_roce.prom` | `spark_roce_hw_counter_total` from `/sys/class/infiniband/*/ports/*/hw_counters`, `spark_roce_eth_counter_total` from `ethtool -S` on the RDMA netdevs |
| `spark_kernel.prom` | `spark_kernel_event_total{event="xid"\|"nv_err_nomemory"\|"oom_kill"}` from the current-boot kernel journal (incremental cursor; baseline on install) |
| `spark_metrics_status.prom` | `spark_metrics_collector_success{collector=...}` and `spark_metrics_last_success_timestamp_seconds{collector=...}` for GPU, RoCE and kernel collectors |

The script runs every 15 s from a systemd timer; GPU/RoCE are collected each
run, the kernel journal at most once per 55 s. Files are written atomically as
root into `/var/lib/prometheus/node-exporter/` (existing node_exporter textfile
directory) with state under `/var/lib/spark-metrics/`.

## Install (as root on each Spark)

```bash
sudo install -m 0755 bin/spark-metrics /usr/local/bin/spark-metrics
sudo install -m 0644 spark-metrics/spark-metrics.service \
  spark-metrics/spark-metrics.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now spark-metrics.timer
```

## Verify

```bash
sudo systemctl status spark-metrics.timer
sudo /usr/local/bin/spark-metrics
ls -l /var/lib/prometheus/node-exporter/spark_*.prom
curl -s http://localhost:9100/metrics | grep -E '^spark_(gpu|roce|kernel|metrics)_'
```

Prometheus scrapes these automatically through the existing `node` job on both
Sparks. Dashboard: `DGX Spark Hardware` (`grafana/dashboards/vllm/spark-hardware.json`).

## Rollback

```bash
sudo systemctl disable --now spark-metrics.timer
sudo rm -f /etc/systemd/system/spark-metrics.service \
  /etc/systemd/system/spark-metrics.timer /usr/local/bin/spark-metrics
sudo systemctl daemon-reload
sudo rm -f /var/lib/prometheus/node-exporter/spark_*.prom
sudo rm -f /var/lib/spark-metrics/kernel-state.json \
  /var/lib/spark-metrics/status-state.json
sudo rmdir /var/lib/spark-metrics
```
