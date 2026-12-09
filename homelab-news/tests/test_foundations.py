import asyncio
import json
import logging
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import articles
import config
import lib
import runtime
import storage
from storage import save_bytes
from containers import _semver_sort_key, _semver_tag_pattern
from homelab_news.capabilities import configured_capabilities
from homelab_news.configuration import load_settings
from homelab_news.jellyfin import authorization_headers


class JellyfinAuthenticationTests(unittest.TestCase):
    def test_api_key_uses_current_authorization_scheme(self):
        headers = authorization_headers("example-key")
        self.assertNotIn("X-Emby-Token", headers)
        self.assertIn('MediaBrowser Token="example-key"', headers["Authorization"])
        self.assertIn('Client="Homelab News"', headers["Authorization"])


class ConfigurationTests(unittest.TestCase):
    def test_remote_hosts_accept_explicit_and_inferred_labels(self):
        self.assertEqual(
            config.parse_remote_hosts(
                "compute=ssh://monitor@compute.example.invalid,tcp-host:2375"
            ),
            [
                ("compute", "ssh://monitor@compute.example.invalid"),
                ("tcp-host", "tcp://tcp-host:2375"),
            ],
        )

    def test_toml_feature_policy_and_environment_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.toml")
            with open(path, "w", encoding="utf-8") as destination:
                destination.write("[features]\nmedia = false\nupdates = false\n")
            settings = load_settings(path, {"NEWS_FEATURE_MEDIA": "true"})
        self.assertTrue(settings.features.media)
        self.assertFalse(settings.features.updates)
        self.assertTrue(settings.features.loki)

    def test_unknown_feature_configuration_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.toml")
            with open(path, "w", encoding="utf-8") as destination:
                destination.write("[features]\ntelepathy = true\n")
            with self.assertRaisesRegex(ValueError, "unknown feature"):
                load_settings(path, {})

    def test_beszel_policy_loads_from_toml(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.toml")
            with open(path, "w", encoding="utf-8") as destination:
                destination.write(
                    "[beszel]\n"
                    "memory_warn_pct = 95\n"
                    "expected_high_memory_hosts = [\"compute-a\", \"compute-b\"]\n"
                )
            settings = load_settings(path, {})
        self.assertEqual(settings.beszel.memory_warn_pct, 95.0)
        self.assertEqual(
            settings.beszel.expected_high_memory_hosts, ("compute-a", "compute-b")
        )

    def test_beszel_policy_can_be_overridden_from_environment(self):
        settings = load_settings("/does/not/exist", {
            "BESZEL_MEMORY_WARN_PCT": "95",
            "BESZEL_EXPECTED_HIGH_MEMORY_HOSTS": "compute-a, compute-b",
        })
        self.assertEqual(settings.beszel.memory_warn_pct, 95.0)
        self.assertEqual(
            settings.beszel.expected_high_memory_hosts, ("compute-a", "compute-b")
        )

    def test_beszel_defaults_when_config_is_absent(self):
        settings = load_settings("/does/not/exist", {})
        self.assertEqual(settings.beszel.memory_warn_pct, 92.0)
        self.assertEqual(settings.beszel.expected_high_memory_hosts, ())

    def test_unknown_beszel_configuration_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.toml")
            with open(path, "w", encoding="utf-8") as destination:
                destination.write("[beszel]\ntelepathy = true\n")
            with self.assertRaisesRegex(ValueError, "unknown beszel"):
                load_settings(path, {})

    def test_invalid_beszel_memory_threshold_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.toml")
            with open(path, "w", encoding="utf-8") as destination:
                destination.write("[beszel]\nmemory_warn_pct = 101\n")
            with self.assertRaisesRegex(ValueError, "memory_warn_pct"):
                load_settings(path, {})

    def test_capability_report_contains_no_connection_configuration(self):
        settings = load_settings("/does/not/exist", {"NEWS_FEATURE_LOKI": "false"})
        report = configured_capabilities(settings.features)
        self.assertFalse(report["loki"]["enabled"])
        self.assertEqual(set(report["loki"]), {"name", "enabled", "healthy", "detail"})


class StorageTests(unittest.TestCase):
    def test_round_trip_is_atomic_and_preserves_unicode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "nested", "state.json")
            storage.save_json(path, {"headline": "Shōgun"})
            self.assertEqual(storage.load_json(path), {"headline": "Shōgun"})
            self.assertFalse(os.path.exists(f"{path}.tmp"))

    def test_save_json_uses_unique_temp_names(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            sources = []
            real_replace = os.replace

            def capture(src, dst):
                sources.append(src)
                real_replace(src, dst)

            with patch("storage.os.replace", side_effect=capture):
                storage.save_json(path, {"a": 1})
                storage.save_json(path, {"a": 2})
            self.assertEqual(len(sources), 2)
            self.assertNotEqual(sources[0], sources[1])
            self.assertNotIn(f"{path}.tmp", sources)
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o644")

    def test_save_json_returns_success_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            self.assertTrue(storage.save_json(path, {"a": 1}))
            with patch("storage.os.replace", side_effect=OSError("denied")):
                self.assertFalse(storage.save_json(path, {"a": 2}))
            self.assertEqual(storage.load_json(path), {"a": 1})
            self.assertEqual(os.listdir(directory), ["state.json"])

    def test_invalid_json_is_reported_and_returns_none(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "invalid.json")
            with open(path, "w", encoding="utf-8") as destination:
                destination.write("{")
            with self.assertLogs(storage.log, logging.WARNING):
                self.assertIsNone(storage.load_json(path))


class SaveBytesTests(unittest.TestCase):
    def test_creates_parents_and_replaces_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "images", "a.jpg")
            self.assertTrue(save_bytes(path, b"old"))
            self.assertTrue(save_bytes(path, b"new"))
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), b"new")
            self.assertEqual(os.listdir(os.path.dirname(path)), ["a.jpg"])

    def test_unwritable_target_returns_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = os.path.join(tmp, "file")
            open(blocker, "w").close()
            self.assertFalse(save_bytes(os.path.join(blocker, "a.jpg"), b"x"))


class ArticleContractTests(unittest.TestCase):
    def test_untrusted_articles_are_bounded_and_normalized(self):
        raw = [
            {"headline": "h" * 250, "blurb": "b" * 700, "section": "Unknown"},
            "not an article",
        ]
        result = articles.validate_articles(raw)
        self.assertEqual(len(result), 1)
        self.assertEqual(len(result[0]["headline"]), 200)
        self.assertEqual(len(result[0]["blurb"]), 600)
        self.assertEqual(result[0]["section"], "City Hall")

    def test_fenced_model_response_is_parsed(self):
        parsed = articles.parse_llm_json(
            '```json\n[{"headline":"Status","blurb":"Good"}]\n```'
        )
        self.assertEqual(parsed[0]["headline"], "Status")


class SemverTagTests(unittest.TestCase):
    """A tag with a non-numeric suffix ('3.4.4-alpine') must only ever be
    compared against tags carrying the same suffix — the bare '3.4.4' variant
    is a different image, not a downgrade or upgrade. Regression: edge-gateway's
    haproxy:3.4.4-alpine was reported as an update to '3.4.4' every hour."""

    def _best(self, current, tags):
        pat = _semver_tag_pattern(current)
        matching = [t for t in tags if pat and pat.match(t)]
        if not matching:
            return None
        best = max(matching, key=_semver_sort_key)
        return best if _semver_sort_key(best) > _semver_sort_key(current) else None

    def test_suffix_tag_ignores_bare_variant(self):
        self.assertIsNone(self._best("3.4.4-alpine", ["3.4.4", "3.4.4-alpine", "3.0.5"]))

    def test_suffix_tag_tracks_same_suffix_bump(self):
        self.assertEqual(
            self._best("3.4.4-alpine", ["3.4.4", "3.4.5-alpine", "3.4.4-alpine"]),
            "3.4.5-alpine",
        )

    def test_plain_semver_still_bumps(self):
        self.assertEqual(self._best("v3.4.4", ["v3.4.4", "v3.5.0", "latest"]), "v3.5.0")
        self.assertIsNone(self._best("v3.5.0", ["v3.4.4", "v3.5.0"]))

    def test_sort_key_ignores_suffix(self):
        self.assertEqual(_semver_sort_key("3.4.4-alpine"), (3, 4, 4))

    def test_alpine_revision_suffix_is_ordered(self):
        # '-rN' is an Alpine package revision, not a variant: it must be
        # comparable across revisions and patch levels (regression: nut-upsd).
        self.assertEqual(_semver_sort_key("2.8.5-r1"), (2, 8, 5, 1))
        tags = ["2.8.3-r2", "2.8.3-r4", "2.8.5-r1", "2.8.2-r0", "latest"]
        self.assertEqual(self._best("2.8.3-r4", tags), "2.8.5-r1")
        self.assertIsNone(self._best("2.8.5-r1", tags))
        # a bare '2.8.5' is still a different image, not a match for '-rN'
        self.assertIsNone(self._best("2.8.3-r4", ["2.8.3-r4", "2.8.9"]))


class RuntimeTests(unittest.TestCase):
    def test_nonpositive_interval_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "positive"):
            asyncio.run(runtime.run_loop(AsyncMock(), 0))

    def test_worker_failure_is_logged_before_next_iteration(self):
        function = AsyncMock(side_effect=RuntimeError("temporary"))
        logger = logging.getLogger("runtime-test")
        with patch.object(runtime.asyncio, "sleep", AsyncMock(side_effect=StopAsyncIteration)):
            with self.assertLogs(logger, logging.ERROR) as captured:
                with self.assertRaises(StopAsyncIteration):
                    asyncio.run(runtime.run_loop(function, 60, logger))
        self.assertIn("Run failed", captured.output[0])


if __name__ == "__main__":
    unittest.main()
