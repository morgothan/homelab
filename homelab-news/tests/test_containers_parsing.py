"""Image-ref parsing, semver tag matching, container listing and skopeo flows."""

import asyncio
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import containers


class ParseImageRefTests(unittest.TestCase):
    def test_adds_latest_and_strips_digest(self):
        self.assertEqual(containers.parse_image_ref("example.test/app"), "example.test/app:latest")
        self.assertEqual(containers.parse_image_ref("app:1.2"), "app:1.2")
        self.assertEqual(containers.parse_image_ref("app:1.2@sha256:abc"), "app:1.2")
        self.assertEqual(containers.parse_image_ref("app@sha256:abc"), "app:latest")

    def test_registry_port_is_not_a_tag(self):
        self.assertEqual(containers.parse_image_ref("example.test:5000/app"), "example.test:5000/app:latest")


class SemverTests(unittest.TestCase):
    def test_sort_key_ordering(self):
        tags = ["1.9.0", "1.10.0", "v1.2", "2.8.5-r1", "2.8.5", "2.8.5-r2", "junk"]
        ordered = sorted(tags, key=containers._semver_sort_key)
        self.assertEqual(ordered[0], "junk")
        self.assertLess(containers._semver_sort_key("1.9.0"), containers._semver_sort_key("1.10.0"))
        self.assertLess(containers._semver_sort_key("2.8.5"), containers._semver_sort_key("2.8.5-r1"))
        self.assertLess(containers._semver_sort_key("2.8.5-r1"), containers._semver_sort_key("2.8.5-r2"))
        self.assertEqual(containers._semver_sort_key("3.4.4-alpine"), (3, 4, 4))
        self.assertEqual(containers._semver_sort_key("latest"), (0,))

    def test_tag_pattern_matching(self):
        pat = containers._semver_tag_pattern("3.4.4-alpine")
        self.assertTrue(pat.match("3.4.5-alpine"))
        self.assertFalse(pat.match("3.4.5"))
        pat = containers._semver_tag_pattern("v1.2")
        self.assertTrue(pat.match("v1.3"))
        self.assertFalse(pat.match("1.3"))
        self.assertFalse(pat.match("v1.3.1"))
        pat = containers._semver_tag_pattern("2.8.3-r4")
        self.assertTrue(pat.match("2.8.4-r1"))

    def test_non_semver_has_no_pattern(self):
        self.assertIsNone(containers._semver_tag_pattern("latest"))
        self.assertIsNone(containers._semver_tag_pattern("stable"))


class RepoDigestTests(unittest.TestCase):
    def test_set_ignores_entries_without_digest(self):
        self.assertEqual(
            containers._repo_digest_set(["app@sha256:aa", "other@sha256:bb", "no-digest"]),
            {"sha256:aa", "sha256:bb"},
        )
        self.assertEqual(containers._repo_digest_set([]), set())


class ParseContainerLsTests(unittest.TestCase):
    def test_good_and_malformed_lines(self):
        out = (
            b"web\texample.test/web:1.0\t[\"example.test/web@sha256:aa\"]\n"
            b"/db\tdb\tnot-json\n"
            b"short line\n"
            b"\n"
            b"app\tapp:2@sha256:zz\t[]\n"
        )
        self.assertEqual(containers._parse_container_ls(out), [
            {"name": "web", "image": "example.test/web:1.0", "local_digests": {"sha256:aa"}},
            {"name": "db", "image": "db:latest", "local_digests": set()},
            {"name": "app", "image": "app:2", "local_digests": set()},
        ])


class LatestSemverTagTests(unittest.IsolatedAsyncioTestCase):
    async def latest(self, current, tags, digest="sha256:ok"):
        with patch.object(containers, "_skopeo_list_tags", AsyncMock(return_value=tags)), \
             patch.object(containers, "remote_digest", AsyncMock(return_value=(digest, None, None))) as rd:
            result = await containers.latest_semver_tag("example.test/app", current)
        return result, rd

    async def test_picks_newest_matching(self):
        result, rd = await self.latest("1.2.3", ["1.2.3", "1.10.0", "1.9.9", "latest", "2.0.0-rc1"])
        self.assertEqual(result, "1.10.0")
        rd.assert_awaited_once_with("example.test/app:1.10.0")

    async def test_none_when_current_is_newest(self):
        result, _ = await self.latest("1.10.0", ["1.2.3", "1.10.0"])
        self.assertIsNone(result)

    async def test_non_semver_current_skips_listing(self):
        with patch.object(containers, "_skopeo_list_tags", AsyncMock()) as lt:
            self.assertIsNone(await containers.latest_semver_tag("x", "latest"))
        lt.assert_not_awaited()

    async def test_date_stamped_tags_ignored(self):
        result, _ = await self.latest("1.2.3", ["20260101.1.1", "1.2.4"])
        self.assertEqual(result, "1.2.4")

    async def test_only_date_stamped_tags_returns_none(self):
        result, _ = await self.latest("1.2.3", ["20260101.1.1"])
        self.assertIsNone(result)

    async def test_unpullable_best_tag_returns_none(self):
        result, _ = await self.latest("1.2.3", ["1.2.4"], digest=None)
        self.assertIsNone(result)

    async def test_no_tags(self):
        result, _ = await self.latest("1.2.3", [])
        self.assertIsNone(result)


def _proc(returncode=0, out=b"", err=b""):
    proc = MagicMock()
    proc.returncode = returncode
    proc.communicate = AsyncMock(return_value=(out, err))
    proc.kill = MagicMock()
    return proc


class SkopeoTests(unittest.IsolatedAsyncioTestCase):
    async def test_remote_digest_reads_labels(self):
        payload = json.dumps({"Digest": "sha256:aa", "Labels": {
            "org.opencontainers.image.source": "https://example.test/src",
            "org.opencontainers.image.version": "1.2.3"}}).encode()
        with patch.object(containers.os.path, "exists", return_value=False), \
             patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(out=payload))) as spawn:
            result = await containers.remote_digest("example.test/app:1")
        self.assertEqual(result, ("sha256:aa", "https://example.test/src", "1.2.3"))
        self.assertIn("--no-creds", spawn.await_args.args)

    async def test_remote_digest_falls_back_to_no_creds_after_failure(self):
        good = json.dumps({"Digest": "sha256:bb"}).encode()
        procs = [_proc(returncode=1), _proc(out=good)]
        with patch.object(containers.os.path, "exists", return_value=True), \
             patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=procs)) as spawn:
            result = await containers.remote_digest("example.test/app:1")
        self.assertEqual(result, ("sha256:bb", None, None))
        self.assertIn("--authfile", spawn.await_args_list[0].args)
        self.assertIn("--no-creds", spawn.await_args_list[1].args)

    async def test_remote_digest_all_attempts_fail(self):
        with patch.object(containers.os.path, "exists", return_value=False), \
             patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=OSError("no skopeo"))):
            self.assertEqual(await containers.remote_digest("x:1"), (None, None, None))

    async def test_list_tags(self):
        out = json.dumps({"Tags": ["1.0", "2.0"]}).encode()
        with patch.object(containers.os.path, "exists", return_value=False), \
             patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(out=out))):
            self.assertEqual(await containers._skopeo_list_tags("x"), ["1.0", "2.0"])

    async def test_list_tags_bad_json_and_failure(self):
        with patch.object(containers.os.path, "exists", return_value=False):
            with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(out=b"nope"))):
                self.assertEqual(await containers._skopeo_list_tags("x"), [])
            with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(returncode=1))):
                self.assertEqual(await containers._skopeo_list_tags("x"), [])


class SshDetectTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_parses_output(self):
        out = b"web\tweb:1\t[]\n"
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(out=out))):
            result = await containers._run_ssh_detect(["ssh"], "example.test")
        self.assertEqual(result[0]["name"], "web")

    async def test_nonzero_exit_logs_and_returns_empty(self):
        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=_proc(returncode=255, err=b"denied"))), \
             self.assertLogs(containers.log, level="WARNING"):
            self.assertEqual(await containers._run_ssh_detect(["ssh"], "example.test"), [])

    async def test_timeout_kills_and_returns_empty(self):
        proc = _proc()
        proc.returncode = None

        async def fake_wait_for(coro, timeout):
            await coro
            raise asyncio.TimeoutError()

        with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)), \
             patch.object(containers.asyncio, "wait_for", fake_wait_for):
            self.assertEqual(await containers._run_ssh_detect(["ssh"], "example.test"), [])
        proc.kill.assert_called_once()

    async def test_get_containers_ssh_strips_scheme(self):
        with patch.object(containers, "ssh_arguments", return_value=["ssh", "-o", "X"]), \
             patch.object(containers, "_run_ssh_detect", AsyncMock(return_value=[])) as run:
            await containers.get_containers_ssh("ssh://nat@example.test")
        argv = run.await_args.args[0]
        self.assertEqual(argv[:4], ["ssh", "-o", "X", "nat@example.test"])

    async def test_get_containers_pct_validates_ctid(self):
        with self.assertRaises(ValueError):
            await containers.get_containers_pct("example.test", "1; rm")
        with patch.object(containers, "ssh_arguments", return_value=["ssh"]), \
             patch.object(containers, "_run_ssh_detect", AsyncMock(return_value=[])) as run:
            await containers.get_containers_pct("example.test", "104")
        argv = run.await_args.args[0]
        self.assertIn("pct exec 104 --", argv[-1])
        self.assertEqual(run.await_args.args[1], "pct/104@example.test")


def _ctr(name, status="running", health=None):
    state = {"Health": {"Status": health}} if health else {}
    return SimpleNamespace(name=name, status=status, attrs={"State": state})


class ContainerStatusTests(unittest.TestCase):
    def test_classifies_unhealthy_starting_and_standby(self):
        running = [_ctr("web"), _ctr("bad", health="unhealthy"), _ctr("slow", health="starting"),
                   _ctr("traefik-blue")]
        stopped = [_ctr("old", status="exited"), _ctr("traefik-green", status="exited"),
                   _ctr("cf_tunnel", status="exited")]
        dc = MagicMock()
        dc.containers.list.side_effect = lambda all=False: running + stopped if all else running
        with patch.object(containers.docker, "from_env", return_value=dc):
            unhealthy, starting, count = containers.get_container_status()
        self.assertEqual({c.name for c in unhealthy}, {"bad", "old", "cf_tunnel"})
        self.assertEqual([c.name for c in starting], ["slow"])
        self.assertEqual(count, 4)

    def test_docker_error_returns_empty(self):
        with patch.object(containers.docker, "from_env", side_effect=RuntimeError("down")):
            self.assertEqual(containers.get_container_status(), ([], [], 0))

    def test_get_containers_local(self):
        c = SimpleNamespace(name="web", attrs={"Config": {"Image": "web"}, "Image": "sha256:id"})
        dc = MagicMock()
        dc.containers.list.return_value = [c]
        dc.images.get.return_value = SimpleNamespace(attrs={"RepoDigests": ["web@sha256:aa"]})
        with patch.object(containers.docker, "from_env", return_value=dc):
            self.assertEqual(containers.get_containers_local(),
                             [{"name": "web", "image": "web:latest", "local_digests": {"sha256:aa"}}])
        dc.images.get.side_effect = RuntimeError("gone")
        with patch.object(containers.docker, "from_env", return_value=dc):
            self.assertEqual(containers.get_containers_local()[0]["local_digests"], set())


if __name__ == "__main__":
    unittest.main()
