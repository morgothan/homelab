import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import config
import lib
import hindsight
from security import _collect_issues, _group_by_ip, _label_sip_phone_prefix
from correlations import (
    append_events,
    build_cycle_events,
    correlate_events,
    normalize_service,
    record_container_transitions,
    record_update_detections,
    targeted_recall_queries,
)


def _evt(service: str, observed_at: str, event_type: str = "security.ban_started") -> dict:
    return {
        "event_id": f"{service}-{observed_at}-{event_type}",
        "observed_at": observed_at,
        "event_type": event_type,
        "service": service,
        "source": "docker",
        "severity": "warn",
        "attributes": {},
    }


class CorrelationTests(unittest.TestCase):
    def test_grafana_session_rotation_is_noise(self):
        message = (
            'logger=authn.service level=warn msg="Failed to authenticate request" '
            'client=auth.client.session error="[session.token.rotate] '
            'token needs to be rotated"'
        )

        issues, _ = _collect_issues("grafana", [message])

        self.assertEqual(issues, [])

    def test_cloudflared_client_cancellation_is_noise(self):
        messages = [
            'ERR error="Incoming request ended abruptly: context canceled" '
            'connIndex=1 event=1 ingressRule=56 originService=https://traefik',
            'ERR failed to serve incoming request error="Failed to proxy HTTP: '
            'Incoming request ended abruptly: context canceled"',
        ]

        issues, _ = _collect_issues("cf-tunnel-blue", messages)

        self.assertEqual(issues, [])

    def test_cloudflared_connection_loss_remains_alertable(self):
        message = (
            'WRN Serve tunnel error error="connection with edge closed" '
            'connIndex=1 event=0'
        )

        issues, _ = _collect_issues("cf-tunnel-blue", [message])

        self.assertEqual(len(issues), 1)

    def test_log_collection_preserves_observation_window(self):
        issues, counts = _collect_issues("traefik", [
            ("2026-08-24T12:00:00+00:00", "ERROR backend connection failed"),
            ("2026-08-24T12:02:00+00:00", "ERROR backend connection failed"),
        ])

        self.assertEqual(counts[issues[0]["_key"]], 2)
        self.assertEqual(issues[0]["first_seen"], "2026-08-24T12:00:00+00:00")
        self.assertEqual(issues[0]["last_seen"], "2026-08-24T12:02:00+00:00")

    def test_zero_valued_error_field_is_not_error_level(self):
        line = (
            "kernel: wlan: [0:I:ANY] [UNSPECIFIED] vap-4(wifi2ap7):BTM: STA "
            "02:00:5e:10:00:01 RSSI: -76, candidates: 9, error: 0, flags: ALLOW (0x1)"
        )

        issues, _ = _collect_issues("example-ap", [line])

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["level"], "warn")

    def test_real_error_word_still_sets_error_level(self):
        issues, _ = _collect_issues("traefik", ["backend error: connection refused"])

        self.assertEqual(issues[0]["level"], "error")

    def test_null_error_field_is_not_an_issue(self):
        # TrueNAS audit packs its event payload into a JSON string, so the null
        # error field arrives as \"error\": null inside the outer record.
        line = (
            '@cee:{"TNAUDIT": {"aid": "x", "addr": "203.0.113.10", "user": "admin", '
            '"svc": "MIDDLEWARE", "event": "AUTHENTICATION", "event_data": '
            '"{\\"credentials\\": {\\"credentials\\": \\"UNIX_SOCKET\\"}, \\"error\\": null}", '
            '"success": true}}'
        )

        issues, _ = _collect_issues("example-nas", [line])

        self.assertEqual(issues, [])

    def test_plain_null_error_field_is_not_an_issue(self):
        issues, _ = _collect_issues("example", ['{"msg": "request done", "error": null}'])

        self.assertEqual(issues, [])

    def test_null_error_field_does_not_hide_other_failures(self):
        line = '{"msg": "failed to authenticate", "error": null}'

        issues, _ = _collect_issues("example", [line])

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["level"], "warn")

    def test_failed_audit_with_error_string_is_error_level(self):
        line = (
            '@cee:{"TNAUDIT": {"aid": "x", "addr": "203.0.113.12", "user": ".UNAUTHENTICATED", '
            '"svc": "MIDDLEWARE", "event": "AUTHENTICATION", "event_data": '
            '"{\\"credentials\\": {\\"credentials\\": \\"LOGIN_PASSWORD\\"}, '
            '\\"error\\": \\"Authentication failed\\"}", "success": false}}'
        )

        issues, _ = _collect_issues("example-nas", [line])

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["level"], "error")

    def test_nonzero_error_field_still_sets_error_level(self):
        issues, _ = _collect_issues("traefik", ["request error: 5"])

        self.assertEqual(issues[0]["level"], "error")

    def test_aliases_normalize_to_shared_service(self):
        self.assertEqual(normalize_service("edge-gateway"), "traefik")
        self.assertEqual(normalize_service("Traefik"), "traefik")

    def test_replica_suffixes_still_collapse_to_the_base_service(self):
        self.assertEqual(normalize_service("traefik-blue"), "traefik")
        self.assertEqual(normalize_service("traefik-1"), "traefik")

    def test_ipv4_addresses_are_not_truncated_by_suffix_stripping(self):
        self.assertEqual(normalize_service("172.18.0.1"), "172.18.0.1")
        self.assertEqual(normalize_service("172.18.0.2"), "172.18.0.2")
        self.assertNotEqual(normalize_service("172.18.0.1"), normalize_service("172.18.0.2"))

    def test_update_detection_and_error_spike_correlate_without_claiming_cause(self):
        observed = "2026-08-24T12:02:00+00:00"
        log_events = build_cycle_events(
            docker_issues=[{
                "source": "traefik",
                "level": "error",
                "message": "backend failures",
                "count": 8,
                "first_seen": "2026-08-24T12:01:00+00:00",
                "last_seen": observed,
            }],
            loki_issues=[],
            bans=[],
            observed_at=observed,
        )
        with tempfile.TemporaryDirectory() as tmp:
            update_events = record_update_detections({"local": {
                "ts": "2026-08-24T12:00:00+00:00",
                "results": [{
                    "container": "edge-gateway",
                    "status": "update_available",
                    "new_version": "v3.6",
                }],
            }}, os.path.join(tmp, "update_state.json"), observed)

        matches = correlate_events(log_events + update_events)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["service"], "traefik")
        self.assertFalse(matches[0]["causation_confirmed"])
        self.assertEqual(matches[0]["minutes_apart"], 2.0)

    def test_different_services_do_not_correlate(self):
        log_events = build_cycle_events(
            docker_issues=[{"source": "loki", "level": "error", "count": 5}],
            loki_issues=[],
            bans=[],
            observed_at="2026-08-24T12:01:00+00:00",
        )
        with tempfile.TemporaryDirectory() as tmp:
            update_events = record_update_detections({"local": {
                "ts": "2026-08-24T12:00:00+00:00",
                "results": [{"container": "traefik", "status": "update_available"}],
            }}, os.path.join(tmp, "update_state.json"), "2026-08-24T12:01:00+00:00")
        self.assertEqual(correlate_events(log_events + update_events), [])

    def test_repeated_warning_is_not_an_error_spike(self):
        events = build_cycle_events(
            docker_issues=[],
            loki_issues=[{
                "source": "example-ap",
                "level": "warn",
                "message": "kernel: BTM: STA 02:00:5e:10:00:01 RSSI: -76, error: 0",
                "count": 28,
                "first_seen": "2026-11-30T05:01:00+00:00",
                "last_seen": "2026-11-30T12:26:00+00:00",
            }],
            bans=[],
            observed_at="2026-11-30T12:26:00+00:00",
        )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "logs.repeated_warning")
        self.assertEqual(events[0]["severity"], "warn")
        self.assertEqual(events[0]["attributes"]["count"], 28)

    def test_repeated_error_remains_an_error_spike(self):
        events = build_cycle_events(
            docker_issues=[],
            loki_issues=[{
                "source": "traefik",
                "level": "error",
                "message": "backend failures",
                "count": 8,
            }],
            bans=[],
            observed_at="2026-11-30T12:26:00+00:00",
        )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "logs.error_spike")
        self.assertEqual(events[0]["severity"], "error")

    def test_update_first_detection_emits_event(self):
        hosts = {"local": {"ts": "2026-08-24T12:00:00+00:00", "results": [{
            "container": "traefik", "status": "update_available", "new_version": "v3.6",
        }]}}
        with tempfile.TemporaryDirectory() as tmp:
            events = record_update_detections(hosts, os.path.join(tmp, "update_state.json"), "")

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "application.update_detected")
        self.assertEqual(events[0]["service"], "traefik")

    def test_update_still_pending_next_cycle_does_not_reemit(self):
        hosts = {"local": {"ts": "2026-08-24T12:00:00+00:00", "results": [{
            "container": "traefik", "status": "update_available", "new_version": "v3.6",
        }]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "update_state.json")
            first = record_update_detections(hosts, path, "")
            second = record_update_detections(hosts, path, "")

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])

    def test_update_version_change_emits_a_new_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "update_state.json")
            record_update_detections({"local": {"ts": "2026-08-24T12:00:00+00:00", "results": [
                {"container": "traefik", "status": "update_available", "new_version": "v3.6"},
            ]}}, path, "")
            events = record_update_detections({"local": {"ts": "2026-08-24T13:00:00+00:00", "results": [
                {"container": "traefik", "status": "update_available", "new_version": "v3.7"},
            ]}}, path, "")

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["attributes"]["new_version"], "v3.7")

    def test_concurrent_callers_do_not_both_emit_for_the_same_new_update(self):
        # today.py and rolling.py both call this via run_news_cycle on independent
        # schedules; an unlocked read-modify-write lets both see no prior state and
        # both emit, double-counting one new update as two.
        import correlations as correlations_module
        real_load_json = correlations_module.load_json

        def slow_load_json(path):
            value = real_load_json(path)
            time.sleep(0.05)
            return value

        hosts = {"local": {"ts": "x", "results": [{
            "container": "traefik", "status": "update_available", "new_version": "v9",
        }]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "update_state.json")
            results = []

            def run():
                results.append(len(record_update_detections(hosts, path, "x")))

            with patch.object(correlations_module, "load_json", side_effect=slow_load_json):
                threads = [threading.Thread(target=run) for _ in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()

        self.assertEqual(sum(results), 1)

    def test_targeted_recall_names_service_and_relevant_history(self):
        event = {
            "service": "traefik",
            "severity": "error",
            "event_type": "logs.error_spike",
        }
        queries = targeted_recall_queries([event], [])
        self.assertEqual(len(queries), 1)
        self.assertIn("Past traefik updates", queries[0])
        self.assertIn("configuration changes", queries[0])
        self.assertIn("logs.error_spike", queries[0])

    def test_event_ledger_deduplicates_events(self):
        event = {
            "event_id": "stable",
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "event_type": "logs.error_observed",
            "service": "traefik",
            "source": "docker",
            "severity": "warn",
            "attributes": {},
        }
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(config, "NEWSROOM_DB", os.path.join(tmp, "newsroom.db")), \
                patch.object(config, "EVENT_LEDGER_FILE", os.path.join(tmp, "events.json")):
            append_events([event])
            retained = append_events([event])
        self.assertEqual(len(retained), 1)

    def test_container_transition_requires_a_prior_image_identity(self):
        first = {"local": {"ts": "2026-08-24T12:00:00+00:00", "results": [{
            "container": "traefik", "_local_digests": ["sha256:old"],
        }]}}
        second = {"local": {"ts": "2026-08-24T12:05:00+00:00", "results": [{
            "container": "traefik", "_local_digests": ["sha256:new"],
        }]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "container_state.json")
            self.assertEqual(record_container_transitions(first, path, ""), [])
            events = record_container_transitions(second, path, "")

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "container.image_changed")
        self.assertEqual(events[0]["service"], "traefik")
        self.assertNotIn("_local_digests", second["local"]["results"][0])


class NetworkGearLogNoiseTests(unittest.TestCase):
    def test_udm_short_lived_process_stat_race_is_noise(self):
        message = (
            "ubios-udapi-server[2143]: process: Process' stime is unknown "
            "(not an error); failed to parse /proc/919352/stat: Short read"
        )
        issues, _ = _collect_issues("edge-udm-pro-max", [message])
        self.assertEqual(issues, [])

    def test_ap_garp_netlink_resource_busy_is_noise(self):
        message = "wevent[7643]: garp.get_ipv4_by_mac(): Netlink error response: Resource busy"
        issues, _ = _collect_issues("backyard-u7prooutdoor", [message])
        self.assertEqual(issues, [])

    def test_sip_registration_success_logged_as_error_is_noise(self):
        message = (
            "USER.INFO [00:00:00:00:00:00][1.0.3.25][869254208] "
            "SigControl(performRegistration):5242:Register transaction got error: "
            "No Error, code:200, retry after: 0"
        )
        issues, _ = _collect_issues("172.18.0.1", [message])
        self.assertEqual(issues, [])

    def test_mcad_retry_chatter_is_noise(self):
        messages = [
            "mca-ctrl[908924]: mca-proto.service_json(): failed to contact mcad",
            "mca-ctrl[908924]: mca-monitor.mca_control_main(): service_json event fail, retry (35 sec left)",
        ]
        issues, _ = _collect_issues("edge-udm-pro-max", messages)
        self.assertEqual(issues, [])

    def test_dhcp_probe_start_event_is_noise(self):
        message = (
            "mcad[5162]: probe-runner.probe_runner_dispatch(): [dhcpv6] start "
            "ifname=eth8 timeout=10 req=2f99add0-965c-4410-b7e7-15c4"
        )
        issues, _ = _collect_issues("edge-udm-pro-max", [message])
        self.assertEqual(issues, [])

    def test_smartctl_unsupported_device_is_noise(self):
        message = 'beszel-agent[4276]: 2026/08/25 16:45:26 INFO smartctl failed device=/dev/sda err="exit status 2"'
        issues, _ = _collect_issues("edge-udm-pro-max", [message])
        self.assertEqual(issues, [])

    def test_smartctl_failure_with_other_exit_status_remains_alertable(self):
        message = 'beszel-agent[4276]: 2026/08/25 16:45:26 INFO smartctl failed device=/dev/sda err="exit status 4"'
        issues, _ = _collect_issues("edge-udm-pro-max", [message])
        self.assertEqual(len(issues), 1)


class JellyfinLogNoiseTests(unittest.TestCase):
    def test_info_ffmpeg_command_with_error_loglevel_is_noise(self):
        message = (
            '[13:56:06] [INF] Trickplay generation: '
            '/usr/lib/jellyfin-ffmpeg/ffmpeg -loglevel error -i file:"episode.mkv"'
        )
        issues, _ = _collect_issues("jellyfin.lan", [message])
        self.assertEqual(issues, [])

    def test_real_jellyfin_sqlite_error_remains_alertable(self):
        message = (
            "Microsoft.Data.Sqlite.SqliteException: SQLite Error 5: "
            "'database is locked'"
        )
        issues, _ = _collect_issues("jellyfin.lan", [message])
        self.assertEqual(len(issues), 1)

    def test_wifi_soft_fail_association_telemetry_is_noise(self):
        message = (
            'stahtd[6247]: [STA-TRACKER].stahtd_dump_event(): {"op":"event",'
            '"message_type":"STA_ASSOC_TRACKER","event_type":"soft fail"}'
        )
        issues, _ = _collect_issues("upstairs-u7-pro", [message])
        self.assertEqual(issues, [])

    def test_unpoller_session_reauth_info_is_noise(self):
        message = (
            "2026/12/10 10:15:30 [INFO] Re-authenticating to UniFi Controller "
            "https://controller.example.test (poll error: unifi.GetDevices(https://controller.example.test): "
            "https://controller.example.test/proxy/network/api/s/default/stat/device: "
            "401 Unauthorized: invalid status code from server)"
        )
        issues, _ = _collect_issues("unifi-poller", [message])
        self.assertEqual(issues, [])

    def test_unpoller_startup_url_timeout_config_is_noise(self):
        message = (
            "2026/12/24 11:58:26 [INFO]    => URL: https://controller.example.test "
            "(verify SSL: false, timeout: 1m0s)"
        )
        issues, _ = _collect_issues("unifi-poller", [message])
        self.assertEqual(issues, [])

    def test_unpoller_real_error_remains_alertable(self):
        message = (
            "2026/12/10 21:28:27 [ERROR] Failed to collect events from controller "
            "https://controller.example.test: unifi.GetSites(): controller: "
            "https://controller.example.test/proxy/network/api/stat/sites: 401 Unauthorized: "
            "invalid status code from server"
        )
        issues, _ = _collect_issues("unifi-poller", [message])
        self.assertEqual(len(issues), 1)

    def test_dhcp_probe_explicit_failure_remains_alertable(self):
        message = "mcad[5162]: probe-runner.probe_runner_dispatch(): [dhcpv6] failed ifname=eth8"
        issues, _ = _collect_issues("edge-udm-pro-max", [message])
        self.assertEqual(len(issues), 1)

    def test_unrelated_registration_failure_remains_alertable(self):
        message = (
            "SigControl(performRegistration):5242:Register transaction got error: "
            "Request Timeout, code:408, retry after: 30"
        )
        issues, _ = _collect_issues("172.18.0.1", [message])
        self.assertEqual(len(issues), 1)


class GroupByIpTests(unittest.TestCase):
    def _issue(self, message: str) -> dict:
        return {"source": "172.18.0.1", "level": "error", "count": 1, "message": message}

    def test_sip_phone_firmware_version_is_not_treated_as_an_ip(self):
        # Grandstream DECT base: [MAC][firmware-version][pid] prefix. The 1.0.3.25
        # is the firmware version, not a source IP — it must not be aggregated on.
        issues = [
            self._issue(f"USER.ERROR [02:00:00:00:00:01][1.0.3.25][{pid}] "
                        "could not download https://fm.grandstream.com/gs/dp755fw.bin (No error)")
            for pid in (111, 222, 333, 444)
        ]
        grouped = _group_by_ip(issues)
        self.assertEqual(len(grouped), 4)
        self.assertFalse(any("patterns from 1.0.3.25" in i["message"] for i in grouped))

    def test_sip_phone_prefix_without_pid_is_not_treated_as_an_ip(self):
        # Some Grandstream messages omit the PID field entirely. These were the
        # form that escaped the original prefix handling in production.
        issues = [
            self._issue("USER.ERROR [02:00:00:00:00:01][1.0.3.25] "
                        f"could not download https://fm.grandstream.com/config-{n}.xml (No error)")
            for n in range(4)
        ]
        grouped = _group_by_ip(issues)
        self.assertEqual(len(grouped), 4)
        self.assertFalse(any("patterns from 1.0.3.25" in i["message"] for i in grouped))

    def test_sip_phone_prefix_is_labeled_for_llm(self):
        without_pid = _label_sip_phone_prefix(
            "USER.ERROR [02:00:00:00:00:01][1.0.3.25] unable to download config data"
        )
        with_pid = _label_sip_phone_prefix(
            "USER.ERROR [02:00:00:00:00:01][1.0.3.25][831509568] transport error"
        )
        self.assertIn("[device 02:00:00:00:00:01][firmware 1.0.3.25]", without_pid)
        self.assertIn("[firmware 1.0.3.25][pid 831509568]", with_pid)

    def test_real_lan_ip_still_aggregates(self):
        issues = [self._issue(f"denied connection from 192.168.1.50 attempt {n}") for n in range(4)]
        grouped = _group_by_ip(issues)
        self.assertEqual(len(grouped), 1)
        self.assertIn("patterns from 192.168.1.50", grouped[0]["message"])
        self.assertEqual(grouped[0]["count"], 4)


class TargetedRecallTests(unittest.TestCase):
    def test_targeted_recall_deduplicates_and_caches_queries(self):
        hindsight._TARGETED_RECALL_CACHE.clear()
        recall = AsyncMock(side_effect=["first", "second"])
        with patch.object(hindsight, "hindsight_recall", recall):
            result = asyncio.run(hindsight.hindsight_targeted_recall(["traefik", "traefik", "loki"]))
            cached = asyncio.run(hindsight.hindsight_targeted_recall(["traefik", "loki"]))

        self.assertEqual(result, "first\nsecond")
        self.assertEqual(cached, result)
        self.assertEqual(recall.await_count, 2)


if __name__ == "__main__":
    unittest.main()
