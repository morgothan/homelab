"""Update-check parsing helpers and the run_homelab_checks combiner."""

import asyncio
import json
import logging
import os
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import updates


class LatestRefTests(unittest.TestCase):
    def test_semver_pinned_maps_to_latest(self):
        self.assertEqual(updates._latest_ref("example.test/app:3.7.1"), "example.test/app:latest")
        self.assertEqual(updates._latest_ref("app:v2.0"), "app:latest")
        self.assertEqual(updates._latest_ref("app:8.8.0-alpine"), "app:latest")

    def test_rolling_or_untagged_is_none(self):
        self.assertIsNone(updates._latest_ref("app:latest"))
        self.assertIsNone(updates._latest_ref("app:master"))
        self.assertIsNone(updates._latest_ref("app"))
        self.assertIsNone(updates._latest_ref("example.test:5000/app"))

    def test_known_github_url(self):
        self.assertEqual(updates._known_github_url("Sonarr"), "https://github.com/Sonarr/Sonarr")
        self.assertIsNone(updates._known_github_url("truenas"))
        self.assertIsNone(updates._known_github_url("nonexistent"))


class ProbeParsingTests(unittest.TestCase):
    def test_glued_marker_and_empty_sections(self):
        out = '==MODELS\n{"data":[]}==TF_VER\n1.2.3\n==EMPTY\n==END\n'
        self.assertEqual(updates._probe_sections(out),
                         {"MODELS": '{"data":[]}', "TF_VER": "1.2.3", "EMPTY": "", "END": ""})

    def test_no_markers(self):
        self.assertEqual(updates._probe_sections("just text"), {})

    def test_model_entries(self):
        self.assertEqual(updates._model_entries('{"data":[{"id":"a"},"x",3]}'), [{"id": "a"}])
        self.assertEqual(updates._model_entries(""), [])
        self.assertEqual(updates._model_entries("not json"), [])
        self.assertEqual(updates._model_entries("[1,2]"), [])
        self.assertEqual(updates._model_entries('{"data":"nope"}'), [])
        self.assertEqual(updates._model_entries(None), [])


class DetectEngineTests(unittest.TestCase):
    def models(self, owner):
        return json.dumps({"data": [{"id": "m", "owned_by": owner}]})

    def test_owner_is_authoritative(self):
        probe = {"MODELS": self.models("TensorFold"), "UNIT_VLLM": "active"}
        self.assertEqual(updates._detect_inference_engine(probe), {"engine": "tensorfold", "serving": True})
        probe = {"MODELS": self.models("vllm"), "UNIT_TF": "active"}
        self.assertEqual(updates._detect_inference_engine(probe), {"engine": "vllm", "serving": True})

    def test_unit_fallback_when_not_serving(self):
        self.assertEqual(updates._detect_inference_engine({"UNIT_TF": "activating"}),
                         {"engine": "tensorfold", "serving": False})
        self.assertEqual(updates._detect_inference_engine({"CTR_TF": "tp2-lane"})["engine"], "tensorfold")
        self.assertEqual(updates._detect_inference_engine({"UNIT_VLLM_USER": "active"})["engine"], "vllm")
        self.assertEqual(updates._detect_inference_engine({"CTR_VLLM": "node_0"})["engine"], "vllm")
        self.assertEqual(updates._detect_inference_engine({"UNIT_TF": "inactive"})["engine"], "")

    def test_unknown_owner_falls_back_then_unknown(self):
        probe = {"MODELS": self.models("someone-else")}
        self.assertEqual(updates._detect_inference_engine(probe), {"engine": "", "serving": True})
        probe["UNIT_VLLM"] = "active"
        self.assertEqual(updates._detect_inference_engine(probe)["engine"], "vllm")


class TensorfoldTests(unittest.TestCase):
    def test_current_version(self):
        probe = {"TF_VER": "0.7.4", "TF_HEAD": "abcd1234", "KIT_TAG": "v0.7.4"}
        self.assertEqual(updates._tensorfold_current_version(probe), "0.7.4, engine abcd1234, kit v0.7.4")
        self.assertEqual(updates._tensorfold_current_version({"KIT_TAG": "v1.0"}), "kit v1.0")
        self.assertEqual(updates._tensorfold_current_version({}), "")

    def test_engine_update_when_upstream_differs(self):
        entries = updates._tensorfold_update_entries(
            {"TF_HEAD": "abcd1234", "TF_UPSTREAM": "ffff0000" + "0" * 32})
        self.assertEqual([e["app"] for e in entries], ["TensorFold engine"])
        self.assertEqual(entries[0]["new_version"], "ffff0000")

    def test_engine_no_update_when_same_or_contained(self):
        same = {"TF_HEAD": "ABCD1234", "TF_UPSTREAM": "abcd1234" + "0" * 32}
        self.assertEqual(updates._tensorfold_update_entries(same), [])
        contained = {"TF_HEAD": "abcd1234", "TF_UPSTREAM": "ffff0000" + "0" * 32, "TF_UPSTREAM_LOCAL": "yes"}
        self.assertEqual(updates._tensorfold_update_entries(contained), [])

    def test_kit_update_picks_newest_same_shape_tag(self):
        probe = {"KIT_TAG": "v0.7.4", "KIT_TAGS": "v0.6.1\nv0.7.4\nv0.7.5\nv0.10.0\nv0.8-beta\n"}
        entries = updates._tensorfold_update_entries(probe)
        self.assertEqual([(e["app"], e["new_version"]) for e in entries], [("TensorFold kit", "v0.10.0")])

    def test_kit_current_is_newest(self):
        probe = {"KIT_TAG": "v0.7.5", "KIT_TAGS": "v0.7.4\nv0.7.5"}
        self.assertEqual(updates._tensorfold_update_entries(probe), [])

    def test_sparkrun_version(self):
        self.assertEqual(updates._sparkrun_version("sparkrun, version 0.4.1"), "0.4.1")
        self.assertEqual(updates._sparkrun_version("no version"), "")
        self.assertEqual(updates._sparkrun_version(None), "")


class VllmVersionTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_available(self):
        with patch.object(updates, "_pypi_version", AsyncMock(return_value="0.5.0")):
            current, ups = await updates._vllm_current_version_and_updates(
                {"SPARKRUN": "0.4.1", "VLLM_BUILD": "0.9"})
        self.assertEqual(current, "0.4.1 vLLM 0.9 in container")
        self.assertEqual(ups, [{"app": "sparkrun", "current_version": "0.4.1", "new_version": "0.5.0"}])

    async def test_up_to_date_and_pypi_failure(self):
        for latest in ("0.4.1", ""):
            with patch.object(updates, "_pypi_version", AsyncMock(return_value=latest)):
                current, ups = await updates._vllm_current_version_and_updates({"SPARKRUN": "0.4.1"})
            self.assertEqual((current, ups), ("0.4.1", []))

    async def test_missing_sparkrun_warns(self):
        with patch.object(updates, "_pypi_version", AsyncMock()) as pypi, \
             self.assertLogs(updates.log, level="WARNING"):
            current, ups = await updates._vllm_current_version_and_updates({"VLLM_BUILD": "0.9"})
        pypi.assert_not_awaited()
        self.assertEqual(ups, [])
        self.assertEqual(current, "vLLM 0.9 in container")


_CHECKS = [
    "check_proxmox_apt", "check_pve_lxc_status", "check_adguard_update", "check_jellyfin_update",
    "check_truenas_apps", "check_homeassistant_update", "check_truenas_update", "check_beszel_update",
    "check_inference_update", "check_spark_apt", "check_traefik_plugins",
]


class RunHomelabChecksTests(unittest.IsolatedAsyncioTestCase):
    def patched(self, overrides=None):
        overrides = overrides or {}
        mocks = {}
        stack = []
        for name in _CHECKS:
            mock = overrides.get(name) or AsyncMock(return_value={"label": name, "status": "done", "updates": []})
            mocks[name] = mock
            stack.append(patch.object(updates, name, mock))
        stack.append(patch.object(updates, "ADGUARD_URLS", [("http://a.example.test", "AdGuard Home"),
                                                            ("http://b.example.test", "AdGuard-Kids")]))
        return mocks, stack

    async def run_checks(self, overrides=None):
        mocks, stack = self.patched(overrides)
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        return mocks, await updates.run_homelab_checks()

    async def test_all_results_keyed(self):
        mocks, sources = await self.run_checks()
        self.assertEqual(list(sources), [
            "proxmox", "proxmox_lxc", "adguard_home", "adguard_kids", "jellyfin", "truenas",
            "home_assistant", "truenas_system", "beszel", "inference", "dgx_spark", "dgx_spark_2",
            "traefik_plugins",
        ])
        self.assertEqual(mocks["check_adguard_update"].await_count, 2)
        self.assertEqual(mocks["check_spark_apt"].await_count, 2)
        hosts = [c.args[1] for c in mocks["check_spark_apt"].await_args_list]
        self.assertEqual(hosts, ["DGX Spark", "DGX Spark 2"])

    async def test_raising_check_surfaces_as_error_source_and_is_logged(self):
        boom = AsyncMock(side_effect=RuntimeError("boom"))
        with self.assertLogs(updates.log, level="ERROR") as logs:
            _, sources = await self.run_checks({"check_jellyfin_update": boom})
        self.assertEqual(sources["jellyfin"]["status"], "error")
        self.assertTrue(sources["jellyfin"]["error"])
        self.assertEqual(sources["jellyfin"]["updates"], [])
        self.assertIn("proxmox", sources)
        self.assertIn("traefik_plugins", sources)
        self.assertTrue(any("jellyfin" in m for m in logs.output))


class _CheckBase(unittest.IsolatedAsyncioTestCase):
    """Patches the module logger so by-design info lines do not reach test output."""

    def setUp(self):
        p = patch.object(updates, "log", MagicMock())
        self.log = p.start()
        self.addCleanup(p.stop)
        httpx_log = logging.getLogger("httpx")
        previous = httpx_log.level
        httpx_log.setLevel(logging.WARNING)  # mock-transport request lines are not output we want
        self.addCleanup(httpx_log.setLevel, previous)


def _patch_http(handler):
    real = httpx.AsyncClient
    return patch.object(updates.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def _ssh(*results):
    return patch.object(updates, "ssh_run", AsyncMock(side_effect=list(results)))


def _release(tag):
    return patch.object(updates, "fetch_github_release_notes",
                        AsyncMock(return_value=(tag, "notes") if tag else None))


class SshCheckTests(_CheckBase):
    async def test_proxmox_apt_parses_upgradable(self):
        out = ("pve-manager/bookworm 8.4.1 amd64 [upgradable from: 8.4.0]\n"
               "garbage line\n"
               "libc6/stable 2.36-9 amd64 [upgradable from: 2.36-8]\n")
        with _ssh((True, out)):
            result = await updates.check_proxmox_apt()
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["updates"], [
            {"package": "pve-manager", "new_version": "8.4.1", "current_version": "8.4.0"},
            {"package": "libc6", "new_version": "2.36-9", "current_version": "2.36-8"},
        ])

    async def test_proxmox_apt_ssh_failure(self):
        with _ssh((False, "timeout")):
            result = await updates.check_proxmox_apt()
        self.assertEqual((result["status"], result["error"], result["updates"]), ("error", "timeout", []))

    async def test_pve_lxc_reports_only_onboot_containers_not_running(self):
        out = "101|web|1|running\n102|db|1|stopped\n103|scratch|0|stopped\nbad|line\n"
        with patch.object(updates, "PVE_SSH_HOST", "pve.example.test"), _ssh((True, out)):
            result = await updates.check_pve_lxc_status()
        self.assertEqual(result["down"], [{"ctid": "102", "name": "db", "status": "stopped"}])

    async def test_pve_lxc_skipped_and_error(self):
        with patch.object(updates, "PVE_SSH_HOST", ""):
            self.assertEqual((await updates.check_pve_lxc_status())["status"], "skipped")
        with patch.object(updates, "PVE_SSH_HOST", "pve.example.test"), _ssh((False, "nope")):
            result = await updates.check_pve_lxc_status()
        self.assertEqual((result["status"], result["down"]), ("error", []))

    async def test_truenas_apps(self):
        apps = json.dumps([{"name": "plex", "human_version": "1.0", "human_latest_version": "1.1"}, {}])
        with _ssh((True, apps)):
            result = await updates.check_truenas_apps()
        self.assertEqual(result["updates"][0], {"app": "plex", "current_version": "1.0", "new_version": "1.1"})
        self.assertEqual(result["updates"][1]["app"], "?")

    async def test_truenas_apps_sudo_retry_and_failures(self):
        with _ssh((False, "denied"), (True, "[]")) as ssh:
            result = await updates.check_truenas_apps()
        self.assertEqual(result["status"], "done")
        self.assertEqual(ssh.await_count, 2)
        self.assertTrue(ssh.await_args.args[1].startswith("sudo "))
        with _ssh((False, "x"), (False, "denied")):
            self.assertEqual((await updates.check_truenas_apps())["status"], "error")
        with _ssh((True, "not json")):
            result = await updates.check_truenas_apps()
        self.assertTrue(result["error"].startswith("parse error"))

    async def test_truenas_system_update(self):
        versions = json.dumps([{"version": {"version": "25.10.1"}}, {"version": {}}])
        with _ssh((True, "25.10.0\n"), (True, versions)):
            result = await updates.check_truenas_update()
        self.assertEqual(result["updates"], [
            {"app": "truenas", "current_version": "25.10.0", "new_version": "25.10.1"}])

    async def test_truenas_system_update_errors(self):
        with _ssh((False, ""), (True, "  ")):
            self.assertEqual((await updates.check_truenas_update())["error"], "empty response")
        with _ssh((True, "1"), (False, "ssh down")):
            self.assertEqual((await updates.check_truenas_update())["error"], "ssh down")
        with _ssh((True, "1"), (True, "{bad")):
            self.assertTrue((await updates.check_truenas_update())["error"].startswith("parse error"))

    async def test_beszel_update(self):
        with _ssh((True, "0.12.0\n")), _release("v0.13.0"):
            result = await updates.check_beszel_update()
        self.assertEqual(result["updates"][0]["new_version"], "0.13.0")
        with _ssh((True, "v0.13.0")), _release("v0.13.0"):
            self.assertEqual((await updates.check_beszel_update())["updates"], [])
        with _ssh((True, "")):
            self.assertEqual((await updates.check_beszel_update())["status"], "error")

    async def test_spark_apt(self):
        out = "nvidia-driver-580/noble 580.2 arm64 [upgradable from: 580.1]\nnoise\n"
        with _ssh((True, out)):
            result = await updates.check_spark_apt("nat@spark.example.test", "DGX Spark")
        self.assertEqual(result["updates"], [
            {"package": "nvidia-driver-580", "current_version": "580.1", "new_version": "580.2"}])
        self.assertEqual((await updates.check_spark_apt("", "DGX Spark"))["status"], "skipped")
        with _ssh((False, "down")):
            self.assertEqual((await updates.check_spark_apt("h", "DGX Spark"))["status"], "error")


class HttpCheckTests(_CheckBase):
    async def test_adguard_update_available_and_current(self):
        handler = lambda req: httpx.Response(200, json={"version": "v0.107.50"})  # noqa: E731
        with _patch_http(handler), _release("v0.107.51"), \
             patch.object(updates, "ADGUARD_USERNAME", "user"), patch.object(updates, "ADGUARD_PASSWORD", "pw"):
            result = await updates.check_adguard_update("http://dns.example.test", "AdGuard")
        self.assertEqual(result["updates"][0]["new_version"], "v0.107.51")
        with _patch_http(handler), _release("0.107.50"):
            result = await updates.check_adguard_update("http://dns.example.test", "AdGuard")
        self.assertEqual(result["updates"], [])

    async def test_adguard_unreachable(self):
        with _patch_http(lambda req: httpx.Response(500)):
            result = await updates.check_adguard_update("http://dns.example.test", "AdGuard")
        self.assertEqual((result["status"], result["updates"]), ("error", []))

    async def test_jellyfin_numeric_compare(self):
        handler = lambda req: httpx.Response(200, json={"Version": "12.0.0"})  # noqa: E731
        with patch.object(updates, "JELLYFIN_URL", "http://jf.example.test"), \
             patch.object(updates, "JELLYFIN_KEY", "fake-key"), _patch_http(handler):
            with _release("v12.0"):
                self.assertEqual((await updates.check_jellyfin_update())["updates"], [])
            with _release("v12.1.0"):
                result = await updates.check_jellyfin_update()
        self.assertEqual(result["updates"][0]["new_version"], "12.1.0")

    async def test_jellyfin_unconfigured_and_down(self):
        with patch.object(updates, "JELLYFIN_URL", ""), patch.object(updates, "JELLYFIN_KEY", ""):
            self.assertEqual((await updates.check_jellyfin_update())["status"], "error")
        with patch.object(updates, "JELLYFIN_URL", "http://jf.example.test"), \
             patch.object(updates, "JELLYFIN_KEY", "fake-key"), _patch_http(lambda r: httpx.Response(503)):
            self.assertEqual((await updates.check_jellyfin_update())["status"], "error")

    async def test_homeassistant(self):
        handler = lambda req: httpx.Response(200, json={"version": "2026.11.1"})  # noqa: E731
        with patch.object(updates, "HOMEASSISTANT_TOKEN", "fake-token"), \
             patch.object(updates, "HOMEASSISTANT_URL", "http://ha.example.test"), _patch_http(handler):
            with _release("2026.11.2"):
                result = await updates.check_homeassistant_update()
            with _release("2026.11.1"):
                same = await updates.check_homeassistant_update()
        self.assertEqual(result["updates"][0]["new_version"], "2026.11.2")
        self.assertEqual(same["updates"], [])
        with patch.object(updates, "HOMEASSISTANT_TOKEN", ""):
            self.assertEqual((await updates.check_homeassistant_update())["status"], "error")

    async def test_pypi_version(self):
        handler = lambda req: httpx.Response(200, json={"info": {"version": " 1.2.3 "}})  # noqa: E731
        with _patch_http(handler):
            self.assertEqual(await updates._pypi_version("sparkrun"), "1.2.3")
        with _patch_http(lambda r: httpx.Response(404)):
            self.assertEqual(await updates._pypi_version("sparkrun"), "")
        self.log.warning.assert_called()


class InferenceCheckTests(_CheckBase):
    async def check(self, *sections, ssh=None):
        probe = "\n".join(f"=={k}\n{v}" for k, v in sections) + "\n==END\n"
        with patch.object(updates, "SPARK_SSH_HOST", "nat@spark.example.test"), \
             _ssh(ssh or (True, probe)):
            return await updates.check_inference_update()

    async def test_skipped_and_probe_failures(self):
        with patch.object(updates, "SPARK_SSH_HOST", ""):
            self.assertEqual((await updates.check_inference_update())["status"], "skipped")
        result = await self.check(ssh=(False, "boom"))
        self.assertEqual((result["status"], result["outage"]), ("error", False))
        result = await self.check(ssh=(True, "no markers"))
        self.assertIn("empty inference probe", result["error"])

    async def test_outage_variants(self):
        result = await self.check(("UNIT_TF", "inactive"), ("MODELS", ""))
        self.assertEqual((result["outage"], result["error"]), (True, "neither TensorFold nor vLLM is running on spark"))
        result = await self.check(("UNIT_TF", "active"), ("CTR_TF", "tp2-lane"), ("MODELS", ""))
        self.assertEqual(result["label"], "TensorFold TP2")
        self.assertEqual(result["error"],
                         "TensorFold TP2 is running but its API endpoint is not answering "
                         "(unit active, container tp2-lane)")
        result = await self.check(("UNIT_VLLM_USER", "active"), ("UNIT_VLLM", ""), ("MODELS", ""))
        self.assertIn("unit active", result["error"])

    async def test_tensorfold_serving_reports_version_and_updates(self):
        models = json.dumps({"data": [{"id": "m", "owned_by": "tensorfold"}]})
        result = await self.check(
            ("MODELS", models), ("TF_VER", "0.7.4"), ("TF_HEAD", "abcd1234"), ("KIT_TAG", "v0.7.4"),
            ("TF_UPSTREAM", "ffff0000" + "0" * 32), ("KIT_TAGS", "v0.7.4\nv0.7.5"))
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["engine"], "tensorfold")
        self.assertEqual(result["current_version"], "0.7.4, engine abcd1234, kit v0.7.4")
        self.assertEqual([u["app"] for u in result["updates"]], ["TensorFold engine", "TensorFold kit"])

    async def test_vllm_serving_checks_sparkrun(self):
        models = json.dumps({"data": [{"id": "m", "owned_by": "vllm"}]})
        with patch.object(updates, "_pypi_version", AsyncMock(return_value="0.5.0")):
            result = await self.check(("MODELS", models), ("SPARKRUN", "sparkrun 0.4.1"))
        self.assertEqual(result["engine"], "vllm")
        self.assertEqual(result["updates"][0]["app"], "sparkrun")

    async def test_serving_unknown_engine(self):
        models = json.dumps({"data": [{"id": "m", "owned_by": "other"}]})
        result = await self.check(("MODELS", models))
        self.assertEqual((result["status"], result["engine"], result["updates"]), ("done", "", []))


class TraefikPluginTests(_CheckBase):
    YML = """\
entryPoints:
  web: {}
experimental:
  plugins:
    geoblock:
      moduleName: "github.com/PascalMinder/geoblock"
      version: "v0.2.0"
    # commented:
    mystery:
      moduleName: github.com/example/unknown
      version: v1.0.0
    robots:
      moduleName: github.com/solution-libre/traefik-plugin-robots-txt
      version: v0.5.0
log:
  level: INFO
"""

    async def run_check(self, text, tag):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "traefik.yml")
            with open(path, "w") as f:
                f.write(text)
            with patch.object(updates, "_TRAEFIK_YML_PATH", path), _release(tag):
                return await updates.check_traefik_plugins()

    async def test_reports_outdated_known_plugins_only(self):
        result = await self.run_check(self.YML, "v0.3.0")
        self.assertEqual([u["app"] for u in result["updates"]], ["geoblock", "robots"])
        self.assertEqual(result["updates"][0]["new_version"], "v0.3.0")
        self.assertEqual(result["updates"][0]["module"], "github.com/PascalMinder/geoblock")
        self.assertIn("_github_url", result["updates"][0])

    async def test_current_plugin_not_reported(self):
        result = await self.run_check(self.YML, "0.2.0")
        self.assertEqual([u["app"] for u in result["updates"]], ["robots"])

    async def test_missing_file_is_error(self):
        with patch.object(updates, "_TRAEFIK_YML_PATH", "/nonexistent/traefik.yml"):
            result = await updates.check_traefik_plugins()
        self.assertEqual(result["status"], "error")


class CheckHostTests(_CheckBase):
    async def check(self, url, containers, digests=None, tag=None):
        sem = asyncio.Semaphore(2)
        digests = digests or {}

        async def fake_digest(ref):
            return digests.get(ref, (None, None, None))

        with patch.object(updates, "_digest_cache", {}), patch.object(updates, "_source_cache", {}), \
             patch.object(updates, "_version_cache", {}), \
             patch.object(updates, "remote_digest", side_effect=fake_digest), \
             patch.object(updates, "latest_semver_tag", AsyncMock(return_value=tag)), \
             patch.object(updates, "get_containers_ssh", AsyncMock(return_value=containers)), \
             patch.object(updates, "get_containers_pct", AsyncMock(return_value=containers)) as pct, \
             patch.object(updates, "get_containers_tcp", MagicMock(return_value=containers)):
            result = await updates._check_host("host", url, sem)
        return result, pct

    async def test_rolling_tag_statuses_sorted(self):
        containers = [
            {"name": "b-current", "image": "img/b:latest", "local_digests": {"sha256:b"}},
            {"name": "a-stale", "image": "img/a:latest", "local_digests": {"sha256:old"}},
            {"name": "c-unknown", "image": "img/c:latest", "local_digests": set()},
            {"name": "d-failed", "image": "img/d:latest", "local_digests": {"sha256:d"}},
        ]
        digests = {
            "img/a:latest": ("sha256:new", "https://example.test/src", None),
            "img/b:latest": ("sha256:b", None, None),
            "img/c:latest": ("sha256:c", None, None),
        }
        result, _ = await self.check("ssh://nat@example.test", containers, digests)
        rows = {r["container"]: r for r in result["results"]}
        self.assertEqual([r["container"] for r in result["results"]][0], "a-stale")
        self.assertEqual(rows["a-stale"]["status"], "update_available")
        self.assertEqual(rows["a-stale"]["_source"], "https://example.test/src")
        self.assertEqual(rows["b-current"]["status"], "current")
        self.assertEqual(rows["c-unknown"]["status"], "unknown")
        self.assertEqual(rows["d-failed"]["status"], "check_failed")
        self.assertEqual(rows["a-stale"]["_local_digests"], ["sha256:old"])

    async def test_semver_pinned_uses_latest_tag(self):
        containers = [{"name": "t", "image": "img/t:1.2.3", "local_digests": set()}]
        digests = {"img/t:1.2.3": ("sha256:t", None, None)}
        result, _ = await self.check("ssh://nat@example.test", containers, digests, tag="1.3.0")
        self.assertEqual(result["results"][0]["status"], "update_available")
        self.assertEqual(result["results"][0]["new_version"], "1.3.0")
        result, _ = await self.check("ssh://nat@example.test", containers, digests, tag=None)
        self.assertEqual(result["results"][0]["status"], "current")

    async def test_pct_url_split_and_listing_failure(self):
        _, pct = await self.check("pct://pve.example.test/104", [])
        pct.assert_awaited_once_with("pve.example.test", "104")
        with patch.object(updates, "get_containers_ssh", AsyncMock(side_effect=RuntimeError("no route"))):
            result = await updates._check_host("host", "ssh://x", asyncio.Semaphore(1))
        self.assertEqual(result["results"][0]["status"], "check_failed")
        self.assertEqual(result["results"][0]["image"], "no route")


if __name__ == "__main__":
    unittest.main()
