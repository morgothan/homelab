import json
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import config
import reader
from articles import SECTION_ORDER

SEERR = "seerr-library-additions"


def _article(headline, section, blurb="", **extra):
    article = {"headline": headline, "blurb": blurb, "section": section}
    article.update(extra)
    return article


def _articles_in(edition, name):
    """Return the articles of the named section block, or an empty list."""
    for group in edition["sections"]:
        if group["name"] == name:
            return group["articles"]
    return []


class ConfigTests(unittest.TestCase):
    def test_reader_feed_file_lives_in_data_dir(self):
        self.assertEqual(config.READER_FEED_FILE, os.path.join(config.DATA_DIR, "reader_feed.json"))


class ArticleIdTests(unittest.TestCase):
    def test_lead_and_section_articles_carry_stable_article_id(self):
        lead = _article("Council Meets", "City Hall", "The council met.")
        other = _article("Water Main Breaks", "Public Works", "Crews responded.")
        record = {"date": "2026-11-20", "newspaper": [lead, other]}
        edition = reader.project_edition(record)
        self.assertEqual(edition["lead"]["article_id"], reader.article_fingerprint(lead))
        section_article = _articles_in(edition, "Public Works")[0]
        self.assertEqual(section_article["article_id"], reader.article_fingerprint(other))
        # Projecting again yields the same id.
        self.assertEqual(reader.project_edition(record)["lead"]["article_id"],
                         edition["lead"]["article_id"])

    def test_media_addition_carries_article_id(self):
        addition = _article("2 New Library Additions", "Arts & Entertainment", source=SEERR,
                            media_additions=["Alpha (2026)"])
        edition = reader.project_edition({"date": "2026-11-20", "newspaper": [addition]})
        projected = _articles_in(edition, "Arts & Entertainment")[0]
        self.assertEqual(projected["article_id"], reader.article_fingerprint(addition))


class ImageProjectionTests(unittest.TestCase):
    def test_projected_article_keeps_image_fields(self):
        article = {"headline": "UPS Steady", "blurb": "Load is normal.", "section": "Weather",
                   "image": "/images/charts/2026-12-09-ups-load.svg", "image_alt": "UPS load"}
        edition = reader.project_edition({"date": "2026-12-09", "newspaper": [article]})
        self.assertEqual(edition["lead"]["image"], article["image"])
        self.assertEqual(edition["lead"]["image_alt"], "UPS load")

    def test_projection_omits_absent_image_fields(self):
        article = {"headline": "City", "blurb": "Status", "section": "City Hall"}
        edition = reader.project_edition({"date": "2026-12-09", "newspaper": [article]})
        self.assertNotIn("image", edition["lead"])
        self.assertNotIn("image_alt", edition["lead"])


class ProjectEditionTests(unittest.TestCase):
    def test_lead_skips_media_additions(self):
        record = {
            "date": "2026-11-20",
            "built_at": "2026-11-20T12:00:00+00:00",
            "generation_status": "ok",
            "newspaper": [
                _article("3 New Library Additions", "Arts & Entertainment", source=SEERR),
                _article("Council Meets", "City Hall"),
            ],
        }
        edition = reader.project_edition(record)
        self.assertEqual(edition["lead"]["headline"], "Council Meets")
        self.assertEqual(_articles_in(edition, "City Hall"), [])

    def test_all_media_edition_has_no_lead(self):
        record = {
            "date": "2026-11-20",
            "newspaper": [
                _article("2 New Library Additions", "Arts & Entertainment", source=SEERR),
            ],
        }
        edition = reader.project_edition(record)
        self.assertIsNone(edition["lead"])
        self.assertEqual(
            [article["headline"] for article in _articles_in(edition, "Arts & Entertainment")],
            ["2 New Library Additions"],
        )

    def test_sections_follow_section_order(self):
        record = {
            "date": "2026-11-20",
            "newspaper": [
                _article("Lead Story", "Weather"),
                _article("Second Story", "Public Works"),
                _article("Third Story", "City Hall"),
            ],
        }
        edition = reader.project_edition(record)
        self.assertEqual(
            [group["name"] for group in edition["sections"]], ["City Hall", "Public Works"]
        )
        self.assertEqual([set(group) for group in edition["sections"]], [{"name", "articles"}, {"name", "articles"}])

    def test_unknown_and_empty_sections_fall_back_to_city_hall(self):
        record = {
            "date": "2026-11-20",
            "newspaper": [
                _article("Lead Story", "Weather"),
                _article("Odd Story", "Sports"),
                _article("Blank Story", ""),
            ],
        }
        edition = reader.project_edition(record)
        headlines = [article["headline"] for article in _articles_in(edition, "City Hall")]
        self.assertEqual(headlines, ["Odd Story", "Blank Story"])

    def test_empty_newspaper_has_no_lead_or_sections(self):
        edition = reader.project_edition({"date": "2026-11-20", "newspaper": []})
        self.assertIsNone(edition["lead"])
        self.assertEqual(edition["sections"], [])

    def test_media_additions_and_source_survive_projection(self):
        record = {
            "date": "2026-11-20",
            "newspaper": [
                _article("Lead Story", "Weather"),
                _article(
                    "2 New Library Additions",
                    "Arts & Entertainment",
                    source=SEERR,
                    media_additions=["Alpha (2026)", "Beta (2025)"],
                ),
            ],
        }
        edition = reader.project_edition(record)
        addition = _articles_in(edition, "Arts & Entertainment")[0]
        self.assertEqual(addition["source"], SEERR)
        self.assertEqual(addition["media_additions"], ["Alpha (2026)", "Beta (2025)"])

    def test_investigations_keep_summary_fields_only(self):
        record = {
            "date": "2026-11-20",
            "newspaper": [],
            "investigations": [
                {
                    "id": "abc123",
                    "headline": "Disk Full",
                    "investigated_at": "2026-11-20T01:00:00+00:00",
                    "confidence": "high",
                    "status": "complete",
                    "finding": "secret detail",
                    "evidence": ["line"],
                },
                "not a report",
            ],
        }
        edition = reader.project_edition(record)
        self.assertEqual(
            edition["investigations"],
            [
                {
                    "id": "abc123",
                    "headline": "Disk Full",
                    "investigated_at": "2026-11-20T01:00:00+00:00",
                    "confidence": "high",
                    "status": "complete",
                }
            ],
        )

    def test_metadata_fields_pass_through(self):
        edition = reader.project_edition(
            {
                "date": "2026-11-20",
                "built_at": "2026-11-20T12:00:00+00:00",
                "generation_status": "stale",
                "newspaper": [],
            }
        )
        self.assertEqual(edition["date"], "2026-11-20")
        self.assertEqual(edition["built_at"], "2026-11-20T12:00:00+00:00")
        self.assertEqual(edition["generation_status"], "stale")


def _report(report_id, headline, finding=""):
    return {"id": report_id, "headline": headline, "finding": finding, "evidence": []}


class InvestigationLinkTests(unittest.TestCase):
    def test_matching_investigation_links_lead_and_section_articles(self):
        record = {
            "date": "2026-11-25",
            "newspaper": [
                _article("Lead Story", "Weather"),
                _article("UniFi Controller Poll Failures Return", "Public Safety",
                         blurb="The controller poll failures keep coming back overnight."),
                _article("Weather Stays Mild", "Weather"),
            ],
            "investigations": [
                _report("rep0001", "UniFi Controller Poll Failures Return",
                        "The controller poll failures keep coming back overnight."),
            ],
        }
        edition = reader.project_edition(record)
        self.assertNotIn("investigation_id", edition["lead"])
        self.assertEqual(_articles_in(edition, "Public Safety")[0]["investigation_id"], "rep0001")
        self.assertNotIn("investigation_id", _articles_in(edition, "Weather")[0])

    def test_score_below_threshold_does_not_link(self):
        record = {
            "date": "2026-11-25",
            "newspaper": [
                _article("Alpha Beta Gamma Delta", "Public Safety",
                         blurb="epsilon zeta eta theta iota kappa lambda omicron rho sigma tau "
                               "upsilon phi chi psi omega"),
            ],
            "investigations": [
                _report("rep0002", "Alpha Beta Gamma Delta",
                        "apple banana cherry date elderberry fig grape honeydew kiwi lemon mango "
                        "nectarine orange papaya quince raspberry strawberry"),
            ],
        }
        edition = reader.project_edition(record)
        self.assertNotIn("investigation_id", edition["lead"])

    def test_fewer_than_minimum_shared_tokens_does_not_link(self):
        record = {
            "date": "2026-11-25",
            "newspaper": [_article("Alpha Beta", "Public Safety")],
            "investigations": [_report("rep0003", "Alpha Beta Gamma")],
        }
        edition = reader.project_edition(record)
        self.assertNotIn("investigation_id", edition["lead"])

    def test_media_additions_never_link(self):
        record = {
            "date": "2026-11-25",
            "newspaper": [
                _article("UniFi Controller Poll Failures Return", "Arts & Entertainment",
                         source=SEERR, media_additions=["Movie One (2026)"]),
            ],
            "investigations": [
                _report("rep0004", "UniFi Controller Poll Failures Return",
                        "The controller poll failures keep coming back overnight."),
            ],
        }
        edition = reader.project_edition(record)
        self.assertIsNone(edition["lead"])
        self.assertNotIn("investigation_id", _articles_in(edition, "Arts & Entertainment")[0])

    def test_related_but_distinct_incident_does_not_link(self):
        record = {
            "date": "2026-11-25",
            "newspaper": [
                _article("GeoBlock API Timeouts Hit Traefik", "Public Safety",
                         blurb="The geoblock middleware logged lookups that could not complete, "
                               "pointing at a slow or unreachable geolocation provider."),
            ],
            "investigations": [
                _report("rep0005", "Authelia Timeouts",
                        "Authelia logged request-timeout errors and Traefik logged a single forward-auth "
                        "call failing with context canceled. The Grafana gzip write failure and "
                        "request-completion errors in the same window are plausibly co-incident client "
                        "artifacts rather than evidence of a sustained auth outage."),
            ],
        }
        edition = reader.project_edition(record)
        self.assertNotIn("investigation_id", edition["lead"])

    def test_multiple_articles_may_link_to_the_same_report(self):
        record = {
            "date": "2026-11-25",
            "newspaper": [
                _article("UniFi Controller Poll Failures Return", "Public Safety",
                         blurb="The controller poll failures keep coming back overnight."),
                _article("UniFi Controller Poll Failures Return Again", "City Hall",
                         blurb="The controller poll failures keep coming back overnight."),
            ],
            "investigations": [
                _report("rep0007", "UniFi Controller Poll Failures Return",
                        "The controller poll failures keep coming back overnight."),
            ],
        }
        edition = reader.project_edition(record)
        self.assertEqual(edition["lead"]["investigation_id"], "rep0007")
        self.assertEqual(edition["sections"][0]["articles"][0]["investigation_id"], "rep0007")

    def test_ambiguous_near_tie_does_not_link(self):
        article = _article("UniFi Controller Poll Failures Return", "Public Safety",
                           blurb="The controller poll failures keep coming back overnight.")
        record = {
            "date": "2026-11-25",
            "newspaper": [article],
            "investigations": [
                _report("rep0011", "UniFi Controller Poll Failures Return",
                        "The controller poll failures keep coming back overnight."),
                _report("rep0012", "UniFi Controller Poll Failures Return",
                        "The controller poll failures keep coming back overnight."),
            ],
        }
        edition = reader.project_edition(record)
        self.assertNotIn("investigation_id", edition["lead"])

    def test_empty_tokens_never_link(self):
        record = {
            "date": "2026-11-25",
            "newspaper": [_article("", "Public Safety")],
            "investigations": [_report("rep0008", "", "")],
        }
        edition = reader.project_edition(record)
        self.assertNotIn("investigation_id", edition["lead"])


class RebuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive_dir = os.path.join(self.temp.name, "archive")
        os.makedirs(self.archive_dir)
        self.index_path = os.path.join(self.archive_dir, "index.json")
        self.feed_path = os.path.join(self.temp.name, "reader_feed.json")

    def _write_day(self, date, newspaper, **extra):
        record = {"date": date, "built_at": f"{date}T12:00:00+00:00", "newspaper": newspaper}
        record.update(extra)
        with open(os.path.join(self.archive_dir, f"{date}.json"), "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        return record

    def test_rebuild_writes_archive_index_and_feed(self):
        self._write_day("2026-11-19", [_article("Older Story", "Weather")], docker_issues=[1, 2], loki_issues=[3])
        self._write_day("2026-11-20", [_article("Newer Story", "City Hall")])
        count = reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)

        self.assertEqual(count, 2)
        with open(self.index_path, encoding="utf-8") as handle:
            index = json.load(handle)
        self.assertEqual(
            index,
            [
                {"date": "2026-11-20", "headline": "Newer Story", "n_issues": 0},
                {"date": "2026-11-19", "headline": "Older Story", "n_issues": 3},
            ],
        )
        with open(self.feed_path, encoding="utf-8") as handle:
            feed = json.load(handle)
        self.assertEqual([edition["date"] for edition in feed["editions"]], ["2026-11-20", "2026-11-19"])
        self.assertEqual(feed["editions"][0]["lead"]["headline"], "Newer Story")
        self.assertIsInstance(feed["editions"][0]["sections"], list)
        self.assertIsInstance(datetime.fromisoformat(feed["generated_at"]), datetime)

    def test_feed_excludes_operational_fields(self):
        self._write_day(
            "2026-11-20",
            [_article("Newer Story", "City Hall")],
            docker_issues=[{"message": "boom"}],
            loki_issues=[{"message": "log"}],
            docker_analysis={"summary": "x"},
            loki_analysis={"summary": "y"},
            bans=[{"ip": "192.0.2.1"}],
        )
        reader.rebuild_reader_feed(self.archive_dir, self.feed_path)
        with open(self.feed_path, encoding="utf-8") as handle:
            content = handle.read()
        for field in ("docker_issues", "loki_issues", "docker_analysis", "loki_analysis", "bans"):
            self.assertNotIn(field, content)
        feed = json.loads(content)
        self.assertEqual(set(feed["editions"][0]), {"date", "built_at", "generation_status", "lead", "sections", "investigations"})

    def test_invalid_day_file_is_skipped(self):
        self._write_day("2026-11-19", [_article("Older Story", "Weather")])
        with open(os.path.join(self.archive_dir, "2026-11-20.json"), "w", encoding="utf-8") as handle:
            handle.write("{not json")
        count = reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)
        self.assertEqual(count, 1)
        with open(self.feed_path, encoding="utf-8") as handle:
            feed = json.load(handle)
        self.assertEqual([edition["date"] for edition in feed["editions"]], ["2026-11-19"])

    def test_malformed_day_is_skipped_and_valid_day_survives(self):
        self._write_day("2026-11-19", [_article("Older Story", "Weather")])
        for date, record in (
            ("2026-11-20", {"date": "2026-11-20", "docker_issues": 5}),
            ("2026-11-21", {"date": "2026-11-21", "newspaper": 7}),
        ):
            with open(os.path.join(self.archive_dir, f"{date}.json"), "w", encoding="utf-8") as handle:
                json.dump(record, handle)
        count = reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)

        self.assertEqual(count, 1)
        with open(self.index_path, encoding="utf-8") as handle:
            index = json.load(handle)
        self.assertEqual(index, [{"date": "2026-11-19", "headline": "Older Story", "n_issues": 0}])
        with open(self.feed_path, encoding="utf-8") as handle:
            feed = json.load(handle)
        self.assertEqual([edition["date"] for edition in feed["editions"]], ["2026-11-19"])

    def test_rebuild_is_idempotent(self):
        self._write_day("2026-11-20", [_article("Story", "Weather")])
        reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)
        with open(self.index_path, encoding="utf-8") as handle:
            first_index = json.load(handle)
        with open(self.feed_path, encoding="utf-8") as handle:
            first_feed = json.load(handle)
        reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)
        with open(self.index_path, encoding="utf-8") as handle:
            second_index = json.load(handle)
        with open(self.feed_path, encoding="utf-8") as handle:
            second_feed = json.load(handle)
        self.assertEqual(first_index, second_index)
        self.assertEqual(first_feed["editions"], second_feed["editions"])

    def test_redaction_applies_to_written_feed(self):
        self._write_day(
            "2026-11-20",
            [_article("Story", "Weather", blurb="token: TESTVALUE")],
        )
        reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)
        with open(self.feed_path, encoding="utf-8") as handle:
            content = handle.read()
        self.assertNotIn("TESTVALUE", content)
        self.assertIn("[REDACTED]", content)

    def test_rebuild_reader_feed_returns_count_without_archive_index(self):
        self._write_day("2026-11-20", [_article("Story", "Weather")])
        count = reader.rebuild_reader_feed(self.archive_dir, self.feed_path)
        self.assertEqual(count, 1)
        self.assertFalse(os.path.exists(self.index_path))

    def test_missing_archive_dir_yields_empty_indexes(self):
        count = reader.rebuild_archive_and_feed(
            os.path.join(self.temp.name, "absent"), self.index_path, self.feed_path
        )
        self.assertEqual(count, 0)
        with open(self.index_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), [])
        with open(self.feed_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["editions"], [])


if __name__ == "__main__":
    unittest.main()
