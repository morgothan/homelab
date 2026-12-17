"""Unit tests for bin/spark-metrics."""

import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_spark_metrics():
    loader = importlib.machinery.SourceFileLoader(
        "spark_metrics", str(REPO_ROOT / "bin" / "spark-metrics")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class SparkMetricsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_spark_metrics()

    def test_parse_gpu_rows_handles_active_and_not_active_throttle(self):
        text = (
            "0, NVIDIA GB10, GPU-test-0001, 74, 0, 48.68, 2392, 3003, "
            "Active, Not Active, Not Active, Not Active\n"
            "1, RTX 4090, GPU-0b2c, [N/A], 55, 100.5, 2520, 3105, "
            "Not Active, Not Active, Active, Active\n"
        )
        rows = self.mod.parse_gpu_rows(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["index"], "0")
        self.assertEqual(rows[0]["name"], "NVIDIA GB10")
        self.assertEqual(rows[0]["temperature"], 74.0)
        self.assertEqual(rows[0]["utilization"], 0.0)
        self.assertEqual(rows[0]["power_draw"], 48.68)
        self.assertEqual(rows[0]["sm_clock_mhz"], 2392.0)
        self.assertEqual(rows[0]["sm_clock_max_mhz"], 3003.0)
        self.assertTrue(rows[0]["throttle_thermal"])
        self.assertFalse(rows[0]["throttle_power"])
        self.assertFalse(rows[0]["throttle_hw"])
        self.assertIsNone(rows[1]["temperature"])
        self.assertTrue(rows[1]["throttle_power"])
        self.assertTrue(rows[1]["throttle_hw"])

    def test_parse_compute_apps_aggregates_by_gpu_and_process(self):
        text = (
            "6615, python3, 1293, GPU-test-0001\n"
            "6952, tensorfold-dsv41, 108756, GPU-test-0001\n"
            "6960, tensorfold-dsv41, 2044, GPU-test-0001\n"
            "7000, other, 10, GPU-missing\n"
        )
        apps = self.mod.parse_compute_apps(text, {"GPU-test-0001": "0"})
        mib = 1024 * 1024
        self.assertEqual(apps[("0", "tensorfold-dsv41")], (108756 + 2044) * mib)
        self.assertEqual(apps[("0", "python3")], 1293 * mib)
        self.assertEqual(apps[("unknown", "other")], 10 * mib)

    def test_render_gpu_metrics_emits_expected_series_and_omits_unknowns(self):
        rows = [
            {
                "index": "0",
                "name": "NVIDIA GB10",
                "uuid": "GPU-test-0001",
                "temperature": 74.0,
                "utilization": 0.0,
                "power_draw": 48.68,
                "sm_clock_mhz": 2392.0,
                "sm_clock_max_mhz": 3003.0,
                "throttle_thermal": False,
                "throttle_power": False,
                "throttle_hw": False,
            }
        ]
        apps = {("0", "tensorfold-dsv41"): 108756 * 1024 * 1024}
        text = self.mod.render_gpu_metrics(rows, apps)
        self.assertIn(
            'spark_gpu_info{gpu="0",name="NVIDIA GB10",uuid="GPU-test-0001"} 1', text
        )
        self.assertIn('spark_gpu_temperature_celsius{gpu="0"} 74', text)
        self.assertIn('spark_gpu_utilization_ratio{gpu="0"} 0', text)
        self.assertIn('spark_gpu_power_watts{gpu="0"} 48.68', text)
        self.assertIn('spark_gpu_clock_current_hertz{gpu="0"} 2392000000', text)
        self.assertIn('spark_gpu_clock_max_hertz{gpu="0"} 3003000000', text)
        self.assertIn(
            'spark_gpu_throttled{gpu="0",reason="thermal"} 0', text
        )
        self.assertIn('spark_gpu_throttled{gpu="0",reason="power"} 0', text)
        self.assertIn('spark_gpu_throttled{gpu="0",reason="hw"} 0', text)
        self.assertIn(
            'spark_gpu_process_memory_bytes{gpu="0",process="tensorfold-dsv41"} 114038931456',
            text,
        )
        # An absent temperature must not produce a zero sample.
        rows[0]["temperature"] = None
        text = self.mod.render_gpu_metrics(rows, {})
        self.assertNotIn("spark_gpu_temperature_celsius", text)
        self.assertNotIn("spark_gpu_process_memory_bytes", text)

    def test_parse_ethtool_counters_filters_watched_counters(self):
        text = (
            "     rx_out_of_buffer: 0\n"
            "     rx_crc_errors_phy: 2\n"
            "     rx_pause_ctrl_phy: 22075\n"
            "     tx_pause_ctrl_phy: 153880\n"
            "     rx_prio3_discards: 4\n"
            "     tx_prio7_pause: 5\n"
            "     rx_pcs_symbol_err_phy: 1\n"
            "     hw_tx_dropped: 99\n"
        )
        counters = self.mod.parse_ethtool_counters(text)
        self.assertEqual(counters["rx_crc_errors_phy"], 2)
        self.assertEqual(counters["rx_pause_ctrl_phy"], 22075)
        self.assertEqual(counters["rx_prio3_discards"], 4)
        self.assertEqual(counters["tx_prio7_pause"], 5)
        self.assertEqual(counters["rx_pcs_symbol_err_phy"], 1)
        self.assertNotIn("hw_tx_dropped", counters)

    def test_read_roce_hw_counters_reads_sysfs_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "infiniband"
            counters = root / "roceP2p1s0f0" / "ports" / "1" / "hw_counters"
            counters.mkdir(parents=True)
            (counters / "packet_seq_err").write_text("3\n")
            (counters / "out_of_buffer").write_text("0\n")
            (counters / "junk").write_text("not-a-number\n")
            (root / "roceP2p1s0f0" / "ports" / "1" / "state").write_text("4: ACTIVE\n")
            result = self.mod.read_roce_hw_counters(root)
            self.assertEqual(
                result,
                [
                    ("roceP2p1s0f0", "1", "out_of_buffer", 0),
                    ("roceP2p1s0f0", "1", "packet_seq_err", 3),
                ],
            )

    def test_read_rdma_netdevs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "infiniband"
            for device, netdev in [
                ("roceP2p1s0f0", "enP2p1s0f0np0"),
                ("rocep1s0f0", "enp1s0f0np0"),
            ]:
                net = root / device / "device" / "net" / netdev
                net.mkdir(parents=True)
            self.assertEqual(
                self.mod.read_rdma_netdevs(root),
                ["enP2p1s0f0np0", "enp1s0f0np0"],
            )

    def test_render_roce_metrics(self):
        text = self.mod.render_roce_metrics(
            [("roceP2p1s0f0", "1", "packet_seq_err", 0)],
            [("enP2p1s0f0np0", "rx_crc_errors_phy", 2)],
        )
        self.assertIn(
            'spark_roce_hw_counter_total{counter="packet_seq_err",device="roceP2p1s0f0",port="1"} 0',
            text,
        )
        self.assertIn(
            'spark_roce_eth_counter_total{counter="rx_crc_errors_phy",device="enP2p1s0f0np0"} 2',
            text,
        )
        self.assertIn("# TYPE spark_roce_hw_counter_total counter", text)
        self.assertIn("# TYPE spark_roce_eth_counter_total counter", text)

    def test_classify_kernel_message(self):
        self.assertEqual(
            self.mod.classify_kernel_message("NVRM: Xid (PCI:0000:01:00): 31, pid=1"),
            "xid",
        )
        self.assertEqual(
            self.mod.classify_kernel_message("nvidia: NV_ERR_NO_MEMORY happened"),
            "nv_err_nomemory",
        )
        self.assertEqual(
            self.mod.classify_kernel_message("Out of memory: Killed process 123 (python3)"),
            "oom_kill",
        )
        self.assertEqual(
            self.mod.classify_kernel_message("oom-kill:constraint=CONSTRAINT_NONE"),
            "oom_kill",
        )
        self.assertIsNone(self.mod.classify_kernel_message("normal kernel message"))

    def test_parse_journal_output(self):
        lines = [
            json.dumps({"MESSAGE": "NVRM: Xid (PCI:0000:01:00): 31", "_BOOT_ID": "abc"}),
            "-- cursor: s=abc;i=123",
            json.dumps({"MESSAGE": [79, 117, 116, 32, 111, 102, 32, 111, 102], "_BOOT_ID": "abc"}),
            json.dumps({"MESSAGE": "NVRM: Xid (PCI:0000:01:00): 79", "_BOOT_ID": "abc"}),
        ]
        cursor, counts = self.mod.parse_journal_output(lines)
        self.assertEqual(cursor, "s=abc;i=123")
        self.assertEqual(counts["xid"], 2)
        self.assertEqual(counts["oom_kill"], 0)
        self.assertEqual(counts["nv_err_nomemory"], 0)

    def test_render_kernel_metrics_emits_all_events(self):
        text = self.mod.render_kernel_metrics({"xid": 2})
        self.assertIn('spark_kernel_event_total{event="xid"} 2', text)
        self.assertIn('spark_kernel_event_total{event="nv_err_nomemory"} 0', text)
        self.assertIn('spark_kernel_event_total{event="oom_kill"} 0', text)
        self.assertIn("# TYPE spark_kernel_event_total counter", text)

    def test_render_status_metrics(self):
        text = self.mod.render_status_metrics(
            {
                "gpu": {"success": True, "last_success": 1765900000.0},
                "roce": {"success": False, "last_success": 1765899900.0},
            }
        )
        self.assertIn('spark_metrics_collector_success{collector="gpu"} 1', text)
        self.assertIn('spark_metrics_collector_success{collector="roce"} 0', text)
        self.assertIn(
            'spark_metrics_last_success_timestamp_seconds{collector="gpu"} 1765900000',
            text,
        )
        self.assertIn(
            'spark_metrics_last_success_timestamp_seconds{collector="roce"} 1765899900',
            text,
        )

    def test_write_atomic_sets_mode_and_replaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.prom"
            self.mod.write_atomic(path, "first\n")
            self.mod.write_atomic(path, "second\n")
            self.assertEqual(path.read_text(), "second\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            self.assertEqual(list(Path(tmp).glob("*.tmp*")), [])

    def test_collect_kernel_baseline_skip_boot_reset_and_incremental(self):
        mod = self.mod
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "kernel-state.json"
            with mock.patch.object(mod, "load_json", return_value=None), mock.patch.object(
                mod, "current_kernel_cursor", return_value="cursor-1"
            ), mock.patch.object(mod, "boot_id", return_value="boot-a"), mock.patch.object(
                mod, "save_json"
            ) as save:
                counts = mod.collect_kernel(state_path, 1000.0)
            self.assertEqual(counts, {"xid": 0, "nv_err_nomemory": 0, "oom_kill": 0})
            saved = save.call_args[0][1]
            self.assertEqual(saved["cursor"], "cursor-1")
            self.assertEqual(saved["boot_id"], "boot-a")
            self.assertEqual(saved["last_scan"], 1000.0)

            state = {
                "boot_id": "boot-a",
                "cursor": "cursor-1",
                "counts": counts,
                "last_scan": 1000.0,
            }
            with mock.patch.object(mod, "load_json", return_value=state), mock.patch.object(
                mod, "read_kernel_journal"
            ) as read:
                self.assertIsNone(mod.collect_kernel(state_path, 1030.0))
                read.assert_not_called()

            with mock.patch.object(mod, "load_json", return_value=state), mock.patch.object(
                mod, "boot_id", return_value="boot-b"
            ), mock.patch.object(
                mod,
                "read_kernel_journal",
                return_value=(
                    "cursor-2",
                    {"xid": 1, "nv_err_nomemory": 0, "oom_kill": 2},
                ),
            ) as read, mock.patch.object(mod, "save_json") as save:
                counts = mod.collect_kernel(state_path, 1100.0)
            read.assert_called_once_with(None)
            self.assertEqual(counts, {"xid": 1, "nv_err_nomemory": 0, "oom_kill": 2})
            saved = save.call_args[0][1]
            self.assertEqual(saved["boot_id"], "boot-b")
            self.assertEqual(saved["cursor"], "cursor-2")

            state = saved
            with mock.patch.object(mod, "load_json", return_value=state), mock.patch.object(
                mod, "boot_id", return_value="boot-b"
            ), mock.patch.object(
                mod,
                "read_kernel_journal",
                return_value=(
                    "cursor-3",
                    {"xid": 0, "nv_err_nomemory": 1, "oom_kill": 1},
                ),
            ) as read, mock.patch.object(mod, "save_json"):
                counts = mod.collect_kernel(state_path, 1200.0)
            read.assert_called_once_with("cursor-2")
            self.assertEqual(counts, {"xid": 1, "nv_err_nomemory": 1, "oom_kill": 3})


if __name__ == "__main__":
    unittest.main()
