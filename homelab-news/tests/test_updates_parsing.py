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
import update_intel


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
        self.assertEqual([e["app"] for e in entries], ["Mia 1214 recipe"])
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
    "check_proxmox_apt", "check_pve_lxc_status", "check_adguard_update",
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
            "proxmox", "proxmox_lxc", "adguard_home", "adguard_kids", "truenas",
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
            _, sources = await self.run_checks({"check_truenas_apps": boom})
        self.assertEqual(sources["truenas"]["status"], "error")
        self.assertTrue(sources["truenas"]["error"])
        self.assertEqual(sources["truenas"]["updates"], [])
        self.assertIn("proxmox", sources)
        self.assertIn("traefik_plugins", sources)
        self.assertTrue(any("truenas" in m for m in logs.output))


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
        self.assertEqual([u["app"] for u in result["updates"]], ["Mia 1214 recipe", "TensorFold kit"])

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


class EnrichUpdateIntelligenceTests(_CheckBase):
    def cache_path(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return os.path.join(temp.name, "cache.json")

    async def test_apt_shared_changelog_groups_duplicates_and_caches(self):
        notes = "SECURITY UPDATE: fix CVE-2026-1"
        url = "https://changelogs.example.invalid/pool/main/s/sudo/sudo_1.1/changelog"
        key = update_intel.analysis_key("apt", "sudo", "", "1.1", notes)

        def make_sources():
            return {
                "proxmox": {"label": "Proxmox VE", "status": "done", "updates": []},
                "dgx_spark": {"label": "DGX Spark", "status": "done", "updates": [
                    {"package": "sudo", "current_version": "1.0", "new_version": "1.1"},
                    {"package": "sudo-ldap", "current_version": "1.0", "new_version": "1.1"},
                    {"package": "nvidia-container-toolkit", "current_version": "1.0", "new_version": "1.1"},
                ]},
                "dgx_spark_2": {"label": "DGX Spark 2", "status": "done", "updates": [
                    {"package": "sudo", "current_version": "1.0", "new_version": "1.1"},
                ]},
            }

        long_summary = (
            "Fixes a sudo security issue; no breaking changes; both Spark nodes affected. " * 12
        ).strip()
        analyze = AsyncMock(return_value={key: {
            "changelog_analysis": long_summary,
            "breaking": False,
        }})
        with patch.object(update_intel, "UPDATE_ANALYSIS_CACHE_FILE", self.cache_path()), \
             patch.object(update_intel, "apt_changelog_urls",
                          AsyncMock(return_value={"sudo": url, "sudo-ldap": url})) as urls, \
             patch.object(update_intel, "apt_package_info", AsyncMock(return_value={
                 "sudo": {"source": "sudo", "description": "Provide limited super user privileges"},
                 "sudo-ldap": {"source": "sudo", "description": ""},
             })), \
             patch.object(update_intel, "fetch_text", AsyncMock(return_value=notes)) as fetch, \
             patch.object(updates, "PVE_SSH_HOST", "pve.example.invalid"), \
             patch.object(updates, "SPARK_SSH_HOST", "spark.example.invalid"), \
             patch.object(updates, "SPARK2_SSH_HOST", "spark2.example.invalid"), \
             patch.object(updates, "llm_update_analyses", analyze):
            sources = make_sources()
            await updates.enrich_update_intelligence({}, sources)

            analyze.assert_awaited_once()
            items = analyze.await_args.args[0]
            self.assertEqual(len(items), 1)
            item = items[0]
            self.assertEqual(item["id"], key)
            self.assertEqual((item["kind"], item["name"]), ("apt", "sudo"))
            self.assertEqual(item["applies_to"], ["DGX Spark", "DGX Spark 2"])
            self.assertEqual(item["changelog"], notes)
            self.assertIn("sudo 1.0 → 1.1", item["packages"])
            self.assertIn("sudo-ldap 1.0 → 1.1", item["packages"])
            self.assertEqual(item["description"], "Provide limited super user privileges")
            self.assertEqual(urls.await_count, 2)
            passed_versions = [call.args[3] for call in urls.await_args_list]
            self.assertIn(
                {"sudo": "1.1", "sudo-ldap": "1.1", "nvidia-container-toolkit": "1.1"},
                passed_versions)
            self.assertEqual(fetch.await_count, 1)

            rows = [row for src in sources.values() for row in src["updates"]]
            self.assertEqual(rows[0]["changelog_analysis"], long_summary)
            self.assertGreater(len(rows[0]["changelog_analysis"]), 600)
            self.assertIs(rows[0]["breaking"], False)
            self.assertIs(rows[1]["breaking"], False)
            self.assertIs(rows[3]["breaking"], False)
            self.assertNotIn("analysis_status", rows[0])
            self.assertNotIn("analysis_status", rows[1])
            self.assertNotIn("analysis_status", rows[3])
            self.assertNotIn("changelog_analysis", rows[2])
            self.assertNotIn("breaking", rows[2])

            self.assertEqual(update_intel.load_cache(), {key: {
                "changelog_analysis": long_summary,
                "breaking": False,
            }})

            analyze.reset_mock()
            second = make_sources()
            await updates.enrich_update_intelligence({}, second)
            analyze.assert_not_awaited()
            second_rows = [row for src in second.values() for row in src["updates"]]
            self.assertIs(second_rows[0]["breaking"], False)
            self.assertEqual(second_rows[0]["changelog_analysis"], rows[0]["changelog_analysis"])
            self.assertNotIn("analysis_status", second_rows[0])

    async def test_docker_github_postgres_fallback_and_manual_rows(self):
        web_key = update_intel.analysis_key(
            "docker_rebuild", "app/app:latest", "latest", "v3.2.0", "Bug fixes.")
        pg_key = update_intel.analysis_key(
            "docker", "postgres:18.7-trixie", "18.7-trixie", "19.0-trixie",
            "Migration to Version 19 requires pg_upgrade.")
        plugin_key = update_intel.analysis_key(
            "app", "fail2ban", "v0.11.0", "v0.11.1", "Status handler fix.")

        async def fake_release(url):
            if url.endswith("/acme/app"):
                return ("v3.2.0", "Bug fixes.")
            if url.endswith("/fail2ban"):
                return ("v0.11.1", "Status handler fix.")
            return None

        hosts = {"host.example.invalid": {"results": [
            {"status": "update_available", "container": "web",
             "image": "app/app:latest", "_source": "https://github.com/acme/app"},
            {"status": "update_available", "container": "db",
             "image": "postgres:18.7-trixie", "new_version": "19.0-trixie"},
        ]}}
        sources = {
            "traefik_plugins": {"label": "Traefik Plugins", "status": "done", "updates": [
                {"app": "fail2ban", "current_version": "v0.11.0", "new_version": "v0.11.1",
                 "_github_url": "https://github.com/tomMoulard/fail2ban"},
            ]},
            "inference": {"label": "TensorFold TP2", "status": "done", "updates": [
                {"app": "Mia 1214 recipe", "current_version": "a", "new_version": "b",
                 "changelog_analysis": "manual hint"},
            ]},
        }
        analyze = AsyncMock(return_value={
            web_key: {"changelog_analysis": "Fixes a web bug; no breaking changes.", "breaking": False},
            pg_key: {"changelog_analysis": "Major version jump requires pg_upgrade.", "breaking": True},
            plugin_key: {"changelog_analysis": "Fixes status handling; safe to apply.", "breaking": False},
        })
        with patch.object(update_intel, "UPDATE_ANALYSIS_CACHE_FILE", self.cache_path()), \
             patch.object(updates, "fetch_github_release_notes", AsyncMock(side_effect=fake_release)), \
             patch.object(update_intel, "image_release_notes",
                          AsyncMock(return_value="Migration to Version 19 requires pg_upgrade.")) as fallback, \
             patch.object(updates, "llm_update_analyses", analyze):
            await updates.enrich_update_intelligence(hosts, sources)

        analyze.assert_awaited_once()
        items = {item["id"]: item for item in analyze.await_args.args[0]}
        self.assertEqual(set(items), {web_key, pg_key, plugin_key})
        self.assertEqual(items[web_key]["new_version"], "v3.2.0")
        self.assertEqual((items[web_key]["kind"], items[web_key]["current_version"]),
                         ("docker_rebuild", "latest"))
        self.assertEqual((items[pg_key]["kind"], items[pg_key]["current_version"]),
                         ("docker", "18.7-trixie"))
        self.assertEqual(items[pg_key]["applies_to"], ["host.example.invalid/db"])
        self.assertEqual(items[plugin_key]["applies_to"], ["Traefik Plugins"])
        fallback.assert_awaited_once_with("postgres:18.7-trixie", "19.0-trixie")

        web, db = hosts["host.example.invalid"]["results"]
        self.assertEqual(web["new_version"], "v3.2.0")
        self.assertNotIn("_source", web)
        self.assertEqual(web["changelog_analysis"], "Fixes a web bug; no breaking changes.")
        self.assertEqual(db["changelog_analysis"], "Major version jump requires pg_upgrade.")
        self.assertIs(db["breaking"], True)
        plugin = sources["traefik_plugins"]["updates"][0]
        self.assertNotIn("_github_url", plugin)
        self.assertEqual(plugin["changelog_analysis"], "Fixes status handling; safe to apply.")
        manual = sources["inference"]["updates"][0]
        self.assertEqual(manual["changelog_analysis"], "manual hint")
        self.assertNotIn("breaking", manual)
        self.assertNotIn("analysis_status", web)
        self.assertNotIn("analysis_status", db)
        self.assertNotIn("analysis_status", plugin)
        self.assertNotIn("analysis_status", manual)

    async def test_partial_or_malformed_llm_result_marks_group_failed(self):
        notes = "SECURITY UPDATE: fix"
        url = "https://changelogs.example.invalid/pool/main/s/sudo/sudo_1.1/changelog"
        key = update_intel.analysis_key("apt", "sudo", "", "1.1", notes)
        sources = {"proxmox": {"label": "Proxmox VE", "status": "done", "updates": [
            {"package": "sudo", "current_version": "1.0", "new_version": "1.1"},
            {"package": "sudo-ldap", "current_version": "1.0", "new_version": "1.1"},
        ]}}
        cache_path = self.cache_path()
        with patch.object(update_intel, "UPDATE_ANALYSIS_CACHE_FILE", cache_path), \
             patch.object(update_intel, "apt_changelog_urls",
                          AsyncMock(return_value={"sudo": url, "sudo-ldap": url})), \
             patch.object(update_intel, "apt_package_info", AsyncMock(return_value={})), \
             patch.object(update_intel, "fetch_text", AsyncMock(return_value=notes)), \
             patch.object(updates, "PVE_SSH_HOST", "pve.example.invalid"), \
             patch.object(updates, "llm_update_analyses",
                          AsyncMock(return_value={key: {"changelog_analysis": "", "breaking": "yes"}})):
            await updates.enrich_update_intelligence({}, sources)

        for row in sources["proxmox"]["updates"]:
            self.assertEqual(row.get("analysis_status"), "analysis_failed")
            self.assertNotIn("changelog_analysis", row)
            self.assertNotIn("breaking", row)
        self.assertEqual(update_intel.load_cache(cache_path), {})

    async def test_analysis_batches_are_bounded(self):
        hosts = {"host.example.invalid": {"results": [
            {"status": "update_available", "container": "one", "image": "img/one:latest",
             "_source": "https://github.com/acme/one"},
            {"status": "update_available", "container": "two", "image": "img/two:latest",
             "_source": "https://github.com/acme/two"},
        ]}}

        async def fake_release(url):
            return ("1.0.0", f"notes for {url.rsplit('/', 1)[-1]}")

        analyze = AsyncMock(return_value={})
        with patch.object(update_intel, "UPDATE_ANALYSIS_CACHE_FILE", self.cache_path()), \
             patch.object(updates, "fetch_github_release_notes", AsyncMock(side_effect=fake_release)), \
             patch.object(updates, "ANALYSIS_BATCH_SIZE", 1), \
             patch.object(updates, "llm_update_analyses", analyze):
            await updates.enrich_update_intelligence(hosts, {})

        self.assertEqual(analyze.await_count, 2)
        self.assertTrue(all(len(call.args[0]) == 1 for call in analyze.await_args_list))

    async def test_apt_changelog_excludes_installed_entry(self):
        new_entry = (
            "sudo (1.1-1) noble; urgency=medium\n\n"
            "  * New security fix\n\n"
            " -- Maintainer <m@example.invalid>  Tue, 01 Dec 2026 00:00:00 +0000\n"
        )
        old_entry = (
            "sudo (1.0-1) noble; urgency=medium\n\n"
            "  * Already installed fix\n\n"
            " -- Maintainer <m@example.invalid>  Tue, 01 Nov 2026 00:00:00 +0000\n"
        )
        changelog = new_entry + "\n" + old_entry
        trimmed = new_entry.rstrip()
        url = "https://changelogs.example.invalid/pool/main/s/sudo/sudo_1.1/changelog"
        key = update_intel.analysis_key("apt", "sudo", "", "1.1-1", trimmed)
        sources = {"proxmox": {"label": "Proxmox VE", "status": "done", "updates": [
            {"package": "sudo", "current_version": "1.0-1", "new_version": "1.1-1"},
        ]}}
        analyze = AsyncMock(return_value={key: {
            "changelog_analysis": "Fixes a new security bug; no breaking changes.",
            "breaking": False,
        }})
        with patch.object(update_intel, "UPDATE_ANALYSIS_CACHE_FILE", self.cache_path()), \
             patch.object(update_intel, "apt_changelog_urls", AsyncMock(return_value={"sudo": url})), \
             patch.object(update_intel, "apt_package_info", AsyncMock(return_value={})), \
             patch.object(update_intel, "fetch_text", AsyncMock(return_value=changelog)), \
             patch.object(updates, "PVE_SSH_HOST", "pve.example.invalid"), \
             patch.object(updates, "llm_update_analyses", analyze):
            await updates.enrich_update_intelligence({}, sources)

        items = analyze.await_args.args[0]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], key)
        self.assertIn("New security fix", items[0]["changelog"])
        self.assertNotIn("Already installed fix", items[0]["changelog"])
        self.assertEqual(
            sources["proxmox"]["updates"][0]["changelog_analysis"],
            "Fixes a new security bug; no breaking changes.",
        )

    async def test_docker_kind_and_current_tag_derivation(self):
        hosts = {"host.example.invalid": {"results": [
            {"status": "update_available", "container": "pinned",
             "image": "repo/app:1.2.3", "new_version": "1.3.0"},
            {"status": "update_available", "container": "rolling",
             "image": "repo/app:latest"},
            {"status": "update_available", "container": "untagged",
             "image": "repo/app"},
            {"status": "update_available", "container": "port-tagged",
             "image": "host:5000/x/y:1.2"},
            {"status": "update_available", "container": "port-untagged",
             "image": "host:5000/x/y"},
        ]}}
        analyze = AsyncMock(return_value={})
        with patch.object(update_intel, "UPDATE_ANALYSIS_CACHE_FILE", self.cache_path()), \
             patch.object(update_intel, "image_release_notes",
                          AsyncMock(return_value="Release notes")) as fallback, \
             patch.object(updates, "llm_update_analyses", analyze):
            await updates.enrich_update_intelligence(hosts, {})

        items = {item["name"]: item for item in analyze.await_args.args[0]}
        self.assertEqual((items["repo/app:1.2.3"]["kind"],
                          items["repo/app:1.2.3"]["current_version"]), ("docker", "1.2.3"))
        self.assertEqual((items["repo/app:latest"]["kind"],
                          items["repo/app:latest"]["current_version"]), ("docker_rebuild", "latest"))
        self.assertEqual(items["repo/app"]["current_version"], "latest")
        self.assertEqual(items["host:5000/x/y:1.2"]["current_version"], "1.2")
        self.assertEqual(items["host:5000/x/y"]["current_version"], "latest")
        self.assertEqual(fallback.await_count, 5)


if __name__ == "__main__":
    unittest.main()
