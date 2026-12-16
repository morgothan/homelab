"""Unit tests for update_intel changelog evidence and analysis-cache helpers."""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import update_intel


class AptParsingTests(unittest.TestCase):
    def test_parse_changelog_uris_maps_package_filenames(self):
        output = (
            "'https://changelogs.example.invalid/pool/main/s/sudo/sudo_1.2/changelog' "
            "sudo.changelog\n"
            "'https://metadata.example.invalid/p/proxmox-kernel-7.0_7.0.14-34.changelog' "
            "proxmox-kernel-7.0.changelog\n"
            "garbage line\n"
        )
        self.assertEqual(update_intel.parse_apt_changelog_uris(output), {
            "sudo": "https://changelogs.example.invalid/pool/main/s/sudo/sudo_1.2/changelog",
            "proxmox-kernel-7.0": "https://metadata.example.invalid/p/proxmox-kernel-7.0_7.0.14-34.changelog",
        })

    def test_parse_changelog_uris_empty(self):
        self.assertEqual(update_intel.parse_apt_changelog_uris(""), {})

    def test_parse_package_info_reads_source_and_description(self):
        output = (
            "sudo\tsudo\tProvide limited super user privileges\n"
            "libarchive13t64\tlibarchive\tMulti-format archive and compression library\n"
            "badline\n"
            "\t\t\n"
        )
        self.assertEqual(update_intel.parse_apt_package_info(output), {
            "sudo": {"source": "sudo", "description": "Provide limited super user privileges"},
            "libarchive13t64": {
                "source": "libarchive",
                "description": "Multi-format archive and compression library",
            },
        })

    def test_apt_source_name_from_ubuntu_and_proxmox_urls(self):
        ubuntu = ("https://changelogs.ubuntu.com/changelogs/pool/main/g/gcc-13/"
                  "gcc-13_13.3.0-6ubuntu2%7e24.04.2/changelog")
        proxmox = ("https://metadata.cdn.proxmox.com/download/changelogs/pve/dists/trixie/"
                   "pve-no-subscription/p/proxmox-kernel-7.0/"
                   "proxmox-kernel-7.0_7.0.14-34.changelog")
        flat = "https://example.invalid/foo/bar_1.0.changelog"
        self.assertEqual(update_intel.apt_source_name(ubuntu), "gcc-13")
        self.assertEqual(update_intel.apt_source_name(proxmox), "proxmox-kernel-7.0")
        self.assertEqual(update_intel.apt_source_name(flat), "bar")
        self.assertEqual(update_intel.apt_source_name(""), "")

class DebianChangelogTrimTests(unittest.TestCase):
    TMUX_CHANGELOG = """tmux (3.4-1ubuntu0.3) noble; urgency=medium

  * d/p/lp2172863-dont-notify-when-unzooming-windows.patch: Avoid double-free
    when destroying zoomed window (LP: #2172863)
  * d/p/lp2172659-do-not-check-control-subscriptions.patch: Fix server crash
    when control client session is destroyed. (LP: #2172659)

 -- Guilherme Puida Moreira <guilherme.moreira@canonical.com>  Wed, 04 Nov 2026 15:51:52 -0300

tmux (3.4-1ubuntu0.2) noble; urgency=medium

  * d/p/lp2169164-uninitialized-notify.patch: Don't notify clients if not
    fully initialized (LP: #2169164)

 -- Grayson Wolf <grayson.wolf@canonical.com>  Mon, 05 Oct 2026 15:45:39 -0400
"""

    def test_trim_to_entries_newer_than_installed_version(self):
        trimmed = update_intel.trim_debian_changelog(self.TMUX_CHANGELOG, "3.4-1ubuntu0.2")
        self.assertIn("tmux (3.4-1ubuntu0.3)", trimmed)
        self.assertIn("LP: #2172863", trimmed)
        self.assertNotIn("LP: #2169164", trimmed)
        self.assertFalse(trimmed.endswith("\n"))

    def test_trim_no_matching_header_returns_unchanged(self):
        text = "tmux (3.4-1ubuntu0.3) noble; urgency=medium\n\n  * fix\n"
        self.assertEqual(update_intel.trim_debian_changelog(text, "9.9"), text)

    def test_trim_empty_current_version_returns_unchanged(self):
        text = "tmux (3.4-1ubuntu0.3) noble; urgency=medium\n\n  * fix\n"
        self.assertEqual(update_intel.trim_debian_changelog(text, ""), text)
        self.assertEqual(update_intel.trim_debian_changelog(text, "   "), text)

    def test_trim_first_header_matches_returns_empty(self):
        text = "tmux (3.4-1ubuntu0.3) noble; urgency=medium\n\n  * fix\n"
        self.assertEqual(update_intel.trim_debian_changelog(text, "3.4-1ubuntu0.3"), "")

    def test_trim_matches_epoch_version_verbatim(self):
        text = (
            "pkg (1:2.3-2) noble; urgency=medium\n\n  * new\n\n"
            "pkg (1:2.3-1) noble; urgency=medium\n\n  * old\n"
        )
        trimmed = update_intel.trim_debian_changelog(text, "1:2.3-1")
        self.assertIn("1:2.3-2", trimmed)
        self.assertNotIn("1:2.3-1", trimmed)
        self.assertEqual(update_intel.trim_debian_changelog(text, "2.3-1"), text)


class AptCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_changelog_urls_batches_safely_quoted_packages(self):
        ssh = AsyncMock(return_value=(True, "'https://example.invalid/sudo.changelog' sudo.changelog\n"))
        info = {"sudo": {"source": "sudo"}, "bad;touch": {"source": "bad;touch"}}
        versions = {"sudo": "1.1", "bad;touch": "2.0"}
        with patch.object(update_intel, "ssh_run", ssh):
            urls = await update_intel.apt_changelog_urls(
                "host.example.invalid", ["sudo", "bad;touch"], info, versions)
        self.assertEqual(urls, {"sudo": "https://example.invalid/sudo.changelog"})
        command = ssh.await_args.args[1]
        self.assertIn("apt-get changelog --print-uris", command)
        self.assertIn("sudo=1.1", command)
        self.assertIn("'bad;touch=2.0'", command)
        self.assertIn("|| true", command)

    async def test_changelog_urls_maps_source_package_to_binary_package(self):
        url = ("https://changelogs.example.invalid/pool/main/liba/libarchive/"
               "libarchive_3.7/changelog")
        ssh = AsyncMock(return_value=(True, f"'{url}' libarchive.changelog\n"))
        info = {"libarchive13t64": {"source": "libarchive", "description": "Archive library"}}
        with patch.object(update_intel, "ssh_run", ssh), \
             patch.object(update_intel, "apt_package_info", AsyncMock(return_value=info)):
            urls = await update_intel.apt_changelog_urls(
                "host.example.invalid", ["libarchive13t64"], versions={"libarchive13t64": "3.7.2"})
        self.assertEqual(urls, {"libarchive13t64": url})

    async def test_changelog_urls_skips_empty_host_or_packages(self):
        ssh = AsyncMock()
        with patch.object(update_intel, "ssh_run", ssh):
            self.assertEqual(await update_intel.apt_changelog_urls("", ["sudo"]), {})
            self.assertEqual(await update_intel.apt_changelog_urls("host.example.invalid", []), {})
        ssh.assert_not_awaited()

    async def test_changelog_urls_handles_ssh_failure(self):
        ssh = AsyncMock(return_value=(False, "timeout"))
        info = {"sudo": {"source": "sudo"}}
        with patch.object(update_intel, "ssh_run", ssh):
            self.assertEqual(
                await update_intel.apt_changelog_urls("host.example.invalid", ["sudo"], info), {})

    async def test_package_info_parses_ssh_output(self):
        ssh = AsyncMock(return_value=(True, "sudo\tsudo\tProvide limited super user privileges\n"))
        with patch.object(update_intel, "ssh_run", ssh):
            info = await update_intel.apt_package_info("host.example.invalid", ["sudo"])
        self.assertEqual(info, {
            "sudo": {"source": "sudo", "description": "Provide limited super user privileges"},
        })
        command = ssh.await_args.args[1]
        self.assertIn("apt-cache show --no-all-versions", command)
        self.assertIn("Source", command)
        self.assertIn("Description", command)


class HtmlAndReleaseNotesTests(unittest.IsolatedAsyncioTestCase):
    def test_html_to_text_strips_tags_and_unescapes(self):
        text = update_intel.html_to_text(
            "<h1>Release 19</h1><p>Migration to Version 19</p>"
            "<ul><li>pg_upgrade &amp; checks</li></ul>")
        self.assertIn("Release 19", text)
        self.assertIn("Migration to Version 19", text)
        self.assertIn("pg_upgrade & checks", text)
        self.assertNotIn("<", text)

    async def test_postgres_release_notes_uses_per_release_page(self):
        fetch = AsyncMock(return_value=(
            "<nav>Site menu</nav><p>Release date: 2026-11-19</p>"
            "<h3>Migration to Version 19</h3><p>pg_upgrade required.</p>"))
        with patch.object(update_intel, "fetch_text", fetch):
            notes = await update_intel.postgres_release_notes("19.0-trixie")
        self.assertIn("Migration to Version 19", notes)
        self.assertNotIn("Site menu", notes)
        self.assertEqual(fetch.await_args.args[0],
                         "https://www.postgresql.org/docs/release/19.0/")

    async def test_postgres_release_notes_falls_back_to_major_docs_page(self):
        fetch = AsyncMock(side_effect=[
            "",
            "<p>Release date: 2026-01-01</p><p>Major release notes</p>",
        ])
        with patch.object(update_intel, "fetch_text", fetch):
            notes = await update_intel.postgres_release_notes("17.5-trixie")
        self.assertIn("Major release notes", notes)
        urls = [call.args[0] for call in fetch.await_args_list]
        self.assertEqual(urls, [
            "https://www.postgresql.org/docs/release/17.5/",
            "https://www.postgresql.org/docs/17/release-17.html",
        ])

    async def test_postgres_release_notes_major_only_uses_docs_page(self):
        fetch = AsyncMock(return_value="<p>Release date: 2026-11-19</p><p>Major notes</p>")
        with patch.object(update_intel, "fetch_text", fetch):
            await update_intel.postgres_release_notes("19")
        self.assertEqual(fetch.await_args.args[0],
                         "https://www.postgresql.org/docs/19/release-19.html")

    async def test_postgres_release_notes_rejects_unparseable_version(self):
        fetch = AsyncMock()
        with patch.object(update_intel, "fetch_text", fetch):
            self.assertEqual(await update_intel.postgres_release_notes("latest"), "")
        fetch.assert_not_awaited()

    async def test_image_release_notes_dispatches_known_repo_only(self):
        with patch.object(update_intel, "postgres_release_notes",
                          AsyncMock(return_value="notes")) as postgres:
            self.assertEqual(await update_intel.image_release_notes("postgres:18.7-trixie", "19.0-trixie"),
                             "notes")
            postgres.assert_awaited_once_with("19.0-trixie")
            self.assertEqual(await update_intel.image_release_notes("nginx:1.27", "1.28"), "")


class CacheTests(unittest.TestCase):
    def test_analysis_key_stable_and_sensitive_to_inputs(self):
        base = update_intel.analysis_key("apt", "sudo", "1.0", "1.1", "notes")
        self.assertEqual(base, update_intel.analysis_key("apt", "sudo", "1.0", "1.1", "notes"))
        self.assertEqual(len(base), 64)
        self.assertNotEqual(base, update_intel.analysis_key("apt", "sudo", "1.0", "1.1", "other"))
        self.assertNotEqual(base, update_intel.analysis_key("apt", "samba", "1.0", "1.1", "notes"))
        self.assertNotEqual(base, update_intel.analysis_key("apt", "sudo", "1.0", "1.2", "notes"))

    def test_cache_round_trip_and_pruning_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cache.json")
            entries = {
                "key": {"changelog_analysis": "Fixes a bug; no breaking changes.", "breaking": False},
            }
            update_intel.save_cache(entries, path)
            with open(path) as handle:
                raw = json.load(handle)
            self.assertEqual(raw["version"], update_intel.CACHE_VERSION)
            self.assertEqual(raw["entries"], entries)
            self.assertEqual(update_intel.load_cache(path), entries)

    def test_cache_preserves_long_analysis_prose(self):
        long_summary = "A" * 700
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cache.json")
            entries = {"key": {"changelog_analysis": long_summary, "breaking": False}}
            update_intel.save_cache(entries, path)
            self.assertEqual(update_intel.load_cache(path), entries)

    def test_cache_ignores_entries_from_stale_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cache.json")
            with open(path, "w") as handle:
                json.dump({"version": 1, "entries": {
                    "old": {"changelog_analysis": "old clipped summary", "breaking": False},
                }}, handle)
            self.assertEqual(update_intel.load_cache(path), {})

    def test_cache_load_filters_invalid_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cache.json")
            with open(path, "w") as handle:
                json.dump({"version": update_intel.CACHE_VERSION, "entries": {
                    "good": {"changelog_analysis": "ok", "breaking": True},
                    "bad-summary": {"changelog_analysis": "", "breaking": False},
                    "bad-flag": {"changelog_analysis": "ok", "breaking": "yes"},
                    "bad-shape": "nope",
                }}, handle)
            self.assertEqual(update_intel.load_cache(path), {
                "good": {"changelog_analysis": "ok", "breaking": True},
            })

    def test_cache_missing_or_corrupt_returns_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(update_intel.load_cache(os.path.join(directory, "missing.json")), {})
            path = os.path.join(directory, "corrupt.json")
            with open(path, "w") as handle:
                handle.write("{not json")
            self.assertEqual(update_intel.load_cache(path), {})


if __name__ == "__main__":
    unittest.main()
