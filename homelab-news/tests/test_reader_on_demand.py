"""Reader-requested investigations: start, queue, poll, and cached reuse."""

import asyncio
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import article_snapshots
import config
import investigations
import newsroom_db
import reader_on_demand


DATE = "2026-11-27"
REPORT = {
    "id": "0" * 20,
    "headline": "Resolver Failed Again",
    "investigated_at": f"{DATE}T12:00:00+00:00",
    "confidence": "medium",
    "status": "complete",
}
ARTICLE = {
    "headline": "Resolver Agent Crash",
    "blurb": "Six queries failed this morning.",
    "section": "Public Works",
}
ISSUE = {"source": "resolver-agent", "level": "error", "count": 6,
         "message": "resolver agent crashed"}


def _with_prompt(report):
    """The payload the API serves: the archived report plus its handoff prompt."""
    return {**report, "handoff_prompt": investigations.handoff_prompt(report)}


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def _article_id(article=ARTICLE):
    return investigations.article_fingerprint(article)


def _app():
    app = FastAPI()
    app.include_router(reader_on_demand.router)
    return app


class OnDemandTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.today_path = os.path.join(self.root, "today.json")
        self.rolling_path = os.path.join(self.root, "rolling.json")
        self.archive_dir = os.path.join(self.root, "archive")
        os.makedirs(self.archive_dir)
        self.events_path = os.path.join(self.root, "events.json")
        self.snapshots_path = os.path.join(self.root, "article_snapshots.json")
        self.jobs = {}
        for module, attribute, value in (
            (article_snapshots, "ARTICLE_SNAPSHOTS_FILE", self.snapshots_path),
            (reader_on_demand, "TODAY_FILE", self.today_path),
            (reader_on_demand, "ROLLING_FILE", self.rolling_path),
            (reader_on_demand, "ARCHIVE_DIR", self.archive_dir),
            # The db is fresh per test, so an events.json written before the
            # first ledger read seeds it through the one-time migration.
            (config, "NEWSROOM_DB", os.path.join(self.root, "newsroom.db")),
            (config, "EVENT_LEDGER_FILE", self.events_path),
            (reader_on_demand, "VLLM_URL", "http://model"),
            (reader_on_demand, "VLLM_MODEL", "local"),
            (reader_on_demand, "_jobs", self.jobs),
            (reader_on_demand, "_semaphore", None),
            (reader_on_demand, "_semaphore_loop", None),
            (reader_on_demand, "find_investigation_report", lambda _id: None),
            (reader_on_demand, "find_investigation_by_incident_key", lambda _key: None),
        ):
            patcher = patch.object(module, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        # Keep the migration INFO line from events.json seeding out of test output.
        newsroom_db.log.setLevel(logging.WARNING)
        self.addCleanup(newsroom_db.log.setLevel, logging.NOTSET)

    def _write_live(self, article=ARTICLE, issues=None):
        _write_json(self.today_path, {
            "built_at": f"{DATE}T12:00:00+00:00",
            "newspaper": [article],
            "docker_issues": [],
            "loki_issues": issues if issues is not None else [ISSUE],
            "correlations": [],
        })

    def _write_archive(self, article=ARTICLE, issues=None, date=DATE):
        _write_json(os.path.join(self.archive_dir, f"{date}.json"), {
            "date": date,
            "built_at": f"{date}T12:00:00+00:00",
            "newspaper": [article],
            "docker_issues": [],
            "loki_issues": issues if issues is not None else [ISSUE],
            "correlations": [{"service": "resolver-agent"}],
        })

    def _start(self, client, article_id=None, date=DATE):
        return client.post("/api/reader/investigations/start", json={
            "article_id": article_id or _article_id(),
            "date": date,
        })

    def _poll(self, client, article_id=None, date=DATE, timeout=2.0):
        deadline = time.monotonic() + timeout
        response = None
        while time.monotonic() < deadline:
            response = client.get(
                f"/api/reader/investigations/status/{article_id or _article_id()}",
                params={"date": date},
            )
            if response.json().get("status") not in ("queued", "running"):
                return response
            time.sleep(0.02)
        return response

    def _concurrent_starts(self, payloads, timeout=3.0):
        """POST PAYLOADS concurrently on one event loop, then wait for the jobs."""

        async def scenario():
            transport = httpx.ASGITransport(app=_app())
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://testserver") as client:
                responses = await asyncio.gather(*[
                    client.post("/api/reader/investigations/start", json=payload)
                    for payload in payloads
                ])
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if not any(job.get("status") in ("queued", "running")
                               for job in self.jobs.values()):
                        break
                    await asyncio.sleep(0.02)
            return responses

        return asyncio.run(scenario())


class StoryFieldTests(unittest.TestCase):
    def test_story_includes_image_fields_when_present(self):
        story = reader_on_demand._story({
            **ARTICLE,
            "image": "/images/charts/2026-11-27-blocked-requests.svg",
            "image_alt": "Blocked requests (403) per hour",
        })
        self.assertEqual(story["image"], "/images/charts/2026-11-27-blocked-requests.svg")
        self.assertEqual(story["image_alt"], "Blocked requests (403) per hour")

    def test_story_omits_image_fields_when_absent(self):
        self.assertEqual(reader_on_demand._story(ARTICLE), ARTICLE)


class StartTests(OnDemandTestCase):
    def test_eligible_story_schedules_one_investigation_and_reports_completion(self):
        self._write_live()
        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)) as investigate:
            with TestClient(_app()) as client:
                started = self._start(client)
                self.assertEqual(started.status_code, 202)
                body = started.json()
                self.assertIn(body["status"], ("queued", "running"))
                self.assertEqual(body["story"], {
                    "headline": ARTICLE["headline"],
                    "blurb": ARTICLE["blurb"],
                    "section": ARTICLE["section"],
                })

                finished = self._poll(client)
                self.assertEqual(finished.status_code, 200)
                self.assertEqual(finished.json()["status"], "complete")
                self.assertEqual(finished.json()["report"], _with_prompt(REPORT))
                investigate.assert_awaited_once()

    def test_duplicate_start_does_not_schedule_a_second_investigation(self):
        self._write_live()

        async def slow_investigation(**_kwargs):
            await asyncio.sleep(0.1)
            return REPORT

        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(side_effect=slow_investigation)) as investigate:
            with TestClient(_app()) as client:
                first = self._start(client)
                second = self._start(client)
                self.assertEqual(first.status_code, 202)
                self.assertEqual(second.status_code, 202)
                self.assertIn(second.json()["status"], ("queued", "running"))
                self.assertEqual(self._poll(client).json()["status"], "complete")
                investigate.assert_awaited_once()

    def test_simultaneous_starts_for_one_key_schedule_one_investigation(self):
        self._write_live()
        payload = {"article_id": _article_id(), "date": DATE}

        async def slow_investigation(**_kwargs):
            await asyncio.sleep(0.1)
            return REPORT

        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(side_effect=slow_investigation)) as investigate:
            responses = self._concurrent_starts([payload, payload])

        self.assertEqual([response.status_code for response in responses], [202, 202])
        self.assertEqual(list(self.jobs), [f"{DATE}:{_article_id()}"])
        self.assertEqual(investigate.await_count, 1)
        self.assertEqual(self.jobs[f"{DATE}:{_article_id()}"]["status"], "complete")

    def test_simultaneous_burst_respects_the_active_cap(self):
        articles = [{"headline": f"Resolver Agent Crash {index}",
                     "blurb": "Six queries failed this morning.",
                     "section": "Public Works"} for index in range(5)]
        _write_json(self.today_path, {
            "built_at": f"{DATE}T12:00:00+00:00",
            "newspaper": articles,
            "docker_issues": [],
            "loki_issues": [ISSUE],
            "correlations": [],
        })
        payloads = [{"article_id": investigations.article_fingerprint(article),
                     "date": DATE} for article in articles]

        async def slow_investigation(**_kwargs):
            await asyncio.sleep(0.1)
            return REPORT

        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(side_effect=slow_investigation)) as investigate:
            responses = self._concurrent_starts(payloads)

        codes = sorted(response.status_code for response in responses)
        self.assertEqual(codes, [202, 202, 202, 202, 429])
        self.assertEqual(len(self.jobs), reader_on_demand.MAX_ACTIVE)
        self.assertEqual(investigate.await_count, reader_on_demand.MAX_ACTIVE)

    def test_ineligible_story_returns_reason_without_scheduling(self):
        self._write_live(article={"headline": "Tdarr Update Available",
                                  "blurb": "Version 3 is pending.",
                                  "section": "City Hall"})
        with patch.object(reader_on_demand, "investigate_story", AsyncMock()) as investigate:
            client = TestClient(_app())
            response = self._start(client, _article_id({"headline": "Tdarr Update Available",
                                                        "blurb": "Version 3 is pending."}))

            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["status"], "ineligible")
            self.assertTrue(body["reason"])
            self.assertEqual(body["story"]["headline"], "Tdarr Update Available")
            investigate.assert_not_called()
            self.assertEqual(self.jobs, {})

    def test_cached_archive_report_is_reused_by_article_id(self):
        self._write_live()
        with patch.object(reader_on_demand, "find_investigation_report",
                          return_value=REPORT) as lookup, \
                patch.object(reader_on_demand, "investigate_story", AsyncMock()) as investigate:
            client = TestClient(_app())
            response = self._start(client)

            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["status"], "complete")
            self.assertEqual(body["report"], _with_prompt(REPORT))
            lookup.assert_called_once_with(_article_id())
            investigate.assert_not_called()
            self.assertEqual(self.jobs, {})

    def test_cached_archive_report_is_reused_by_incident_key(self):
        self._write_live()
        with patch.object(reader_on_demand, "find_investigation_report", return_value=None), \
                patch.object(reader_on_demand, "find_investigation_by_incident_key",
                             return_value=REPORT) as lookup, \
                patch.object(reader_on_demand, "investigate_story", AsyncMock()) as investigate:
            client = TestClient(_app())
            response = self._start(client)

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "complete")
            lookup.assert_called_once()
            self.assertNotEqual(lookup.call_args.args[0], "")
            investigate.assert_not_called()

    def test_unknown_article_is_a_stale_404(self):
        self._write_live()
        client = TestClient(_app())

        response = self._start(client, article_id="f" * 20)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["status"], "stale")
        self.assertEqual(response.json()["reason"], reader_on_demand.STALE_REASON)

    def test_archive_record_is_searched_when_no_live_edition_matches(self):
        self._write_archive()
        client = TestClient(_app())

        with patch.object(reader_on_demand, "find_investigation_report", return_value=None), \
                patch.object(reader_on_demand, "find_investigation_by_incident_key",
                             return_value=None):
            response = self._start(client)

        self.assertEqual(response.status_code, 202)

    def test_archive_day_events_make_an_issue_free_story_eligible(self):
        self._write_archive(issues=[])
        _write_json(self.events_path, [
            {"event_id": "a", "observed_at": f"{DATE}T12:00:00+00:00"},
        ])
        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)) as investigate:
            with TestClient(_app()) as client:
                response = self._start(client)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(self._poll(client).json()["status"], "complete")
                investigate.assert_awaited_once()
        events = investigate.await_args.kwargs["events"]
        self.assertEqual([event["event_id"] for event in events], ["a"])

    def test_archive_day_without_evidence_is_still_eligible(self):
        self._write_archive(issues=[])
        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)) as investigate:
            with TestClient(_app()) as client:
                response = self._start(client)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(self._poll(client).json()["status"], "complete")
                investigate.assert_awaited_once()

        self.assertEqual(investigate.await_args.kwargs["issues"], [])
        self.assertEqual(investigate.await_args.kwargs["events"], [])

    def _remember(self, article, date=DATE):
        article_snapshots.remember([{
            "date": date,
            "live": True,
            "lead": {**article, "article_id": investigations.article_fingerprint(article)},
            "sections": [],
        }])

    def test_retired_live_id_schedules_from_its_snapshot_with_empty_evidence(self):
        snapshot = {"headline": "Retired Resolver Story",
                    "blurb": "A resolver agent crashed before the rebuild.",
                    "section": "Public Works"}
        self._remember(snapshot)
        article_id = investigations.article_fingerprint(snapshot)

        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)) as investigate:
            with TestClient(_app()) as client:
                response = self._start(client, article_id=article_id)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(response.json()["story"], snapshot)
                self.assertIn(response.json()["status"], ("queued", "running"))
                self.assertEqual(self._poll(client, article_id=article_id).json()["status"],
                                 "complete")

        self.assertEqual(investigate.await_args.kwargs["issues"], [])
        self.assertEqual(investigate.await_args.kwargs["correlations"], [])
        self.assertEqual(investigate.await_args.kwargs["article"], snapshot)

    def test_retired_live_id_schedules_with_remembered_issue_evidence(self):
        snapshot = {"headline": "Retired Resolver Story",
                    "blurb": "A resolver agent crashed before the rebuild.",
                    "section": "Public Works"}
        article_snapshots.remember([{
            "date": DATE,
            "live": True,
            "lead": {**snapshot, "article_id": investigations.article_fingerprint(snapshot)},
            "sections": [],
        }], {DATE: {"docker_issues": [], "loki_issues": [ISSUE]}})
        article_id = investigations.article_fingerprint(snapshot)

        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)) as investigate:
            with TestClient(_app()) as client:
                response = self._start(client, article_id=article_id)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(self._poll(client, article_id=article_id).json()["status"],
                                 "complete")

        issues = investigate.await_args.kwargs["issues"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["source"], ISSUE["source"])
        self.assertEqual(issues[0]["message"], ISSUE["message"])
        self.assertEqual(issues[0]["count"], ISSUE["count"])

    def test_snapshot_for_another_date_is_stale(self):
        snapshot = {"headline": "Yesterday Resolver Story",
                    "blurb": "Observed a day earlier.",
                    "section": "Public Works"}
        self._remember(snapshot, date="2026-11-26")

        client = TestClient(_app())
        response = self._start(client, article_id=investigations.article_fingerprint(snapshot))

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["status"], "stale")
        self.assertEqual(self.jobs, {})

    def test_events_keep_older_events_beyond_a_thousand_newer_ones(self):
        _write_json(self.events_path, [
            {"event_id": f"n-{index}", "observed_at": f"{DATE}T12:00:00+00:00"}
            for index in range(1001)
        ] + [
            {"event_id": "old-relevant", "observed_at": f"{DATE}T06:00:00+00:00"},
        ])

        events = reader_on_demand._events_for(DATE)

        ids = [event["event_id"] for event in events]
        self.assertEqual(len(events), 1002)
        self.assertEqual(ids[0], "n-0")
        self.assertIn("old-relevant", ids)

    def test_story_only_eligibility_builds_evidence_from_article_text(self):
        self._write_archive(issues=[])
        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)) as investigate:
            with TestClient(_app()) as client:
                response = self._start(client)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(self._poll(client).json()["status"], "complete")

        article = investigate.await_args.kwargs["article"]
        packet = investigations.build_evidence({
            "headline": article["headline"],
            "blurb": article["blurb"],
            "section": article["section"],
        }, [], [], [])
        self.assertEqual(packet["story"]["headline"], ARTICLE["headline"])
        self.assertEqual(packet["story"]["blurb"], ARTICLE["blurb"])
        self.assertEqual(packet["observations"], [])

    def test_routine_marker_stays_ineligible_even_with_events(self):
        article = {"headline": "Tdarr Update Available",
                   "blurb": "Version 3 is pending.",
                   "section": "City Hall"}
        self._write_archive(article=article, issues=[])
        _write_json(self.events_path, [
            {"event_id": "a", "observed_at": f"{DATE}T12:00:00+00:00"},
        ])
        with patch.object(reader_on_demand, "investigate_story", AsyncMock()) as investigate:
            client = TestClient(_app())
            response = self._start(client, _article_id(article))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ineligible")
        self.assertIn("Routine operational", response.json()["reason"])
        investigate.assert_not_called()
        self.assertEqual(self.jobs, {})

    def test_malformed_ids_and_dates_are_400(self):
        self._write_live()
        client = TestClient(_app())

        for payload in (
            {"article_id": "ABC", "date": DATE},
            {"article_id": _article_id() + "\n", "date": DATE},
            {"article_id": "f" * 20, "date": "2026-13-40"},
            {"article_id": _article_id()},
            {"date": DATE},
            {},
        ):
            response = client.post("/api/reader/investigations/start", json=payload)
            self.assertEqual(response.status_code, 400, payload)

    def test_invalid_json_body_is_400(self):
        client = TestClient(_app())

        response = client.post("/api/reader/investigations/start",
                               content=b"not-json",
                               headers={"content-type": "application/json"})

        self.assertEqual(response.status_code, 400)

    def test_start_rejects_text_plain(self):
        self._write_live()
        client = TestClient(_app())

        response = client.post(
            "/api/reader/investigations/start",
            content=json.dumps({"article_id": _article_id(), "date": DATE}),
            headers={"content-type": "text/plain"})

        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json(),
                         {"status": "error", "reason": "Expected application/json."})
        self.assertEqual(self.jobs, {})

    def test_start_accepts_json_with_charset(self):
        self._write_live()
        client = TestClient(_app())

        response = client.post(
            "/api/reader/investigations/start",
            content=json.dumps({"article_id": "f" * 20, "date": DATE}),
            headers={"content-type": "Application/JSON; charset=utf-8"})

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["status"], "stale")

    def test_settled_job_drops_evidence(self):
        self._write_live()
        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)):
            with TestClient(_app()) as client:
                self._start(client)
                self._poll(client)
                time.sleep(0.05)

                (job,) = self.jobs.values()
                self.assertLessEqual(set(job), {"status", "story", "report", "reason"})
                self.assertEqual(job["status"], "complete")

    def test_queue_cap_returns_429_busy(self):
        self._write_live()
        for index in range(reader_on_demand.MAX_ACTIVE):
            self.jobs[f"other-{index}"] = {"status": "running", "story": {}}
        client = TestClient(_app())

        response = self._start(client)

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["status"], "busy")
        self.assertNotIn(f"{DATE}:{_article_id()}", self.jobs)

    def test_errored_job_is_replaced_and_retried(self):
        self._write_live()
        key = f"{DATE}:{_article_id()}"
        self.jobs[key] = {"status": "error", "story": {"headline": ARTICLE["headline"]},
                          "reason": "failed"}
        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)) as investigate:
            with TestClient(_app()) as client:
                response = self._start(client)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(self._poll(client).json()["status"], "complete")
                investigate.assert_awaited_once()

    def test_job_exception_is_reported_as_error_and_can_be_retried(self):
        self._write_live()
        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(side_effect=RuntimeError("boom"))):
            with TestClient(_app()) as client:
                self._start(client)
                failed = self._poll(client)
                self.assertEqual(failed.json()["status"], "error")
                self.assertTrue(failed.json()["reason"])

                with patch.object(reader_on_demand, "investigate_story",
                                  AsyncMock(return_value=REPORT)):
                    retried = self._start(client)
                    self.assertEqual(retried.status_code, 202)
                    self.assertEqual(self._poll(client).json()["status"], "complete")

    def test_events_are_filtered_to_the_requested_eastern_date(self):
        self._write_live()
        _write_json(self.events_path, [
            {"event_id": "a", "observed_at": "2026-11-26T12:00:00+00:00"},
            {"event_id": "b", "observed_at": f"{DATE}T12:00:00+00:00"},
            {"event_id": "c", "observed_at": "garbage"},
        ])
        with patch.object(reader_on_demand, "investigate_story",
                          AsyncMock(return_value=REPORT)) as investigate:
            with TestClient(_app()) as client:
                self._start(client)
                self._poll(client)

        events = investigate.await_args.kwargs["events"]
        # 04:00 UTC on the 27th is still the 26th in Eastern time.
        self.assertEqual([event["event_id"] for event in events], ["b"])

    def test_utc_boundary_events_follow_the_eastern_day(self):
        _write_json(self.events_path, [
            {"event_id": "date-only", "observed_at": DATE},
            {"event_id": "late-utc", "observed_at": f"{DATE}T02:00:00+00:00"},
        ])

        self.assertEqual([event["event_id"]
                          for event in reader_on_demand._events_for(DATE)],
                         ["date-only"])
        self.assertEqual([event["event_id"]
                          for event in reader_on_demand._events_for("2026-11-26")],
                         ["late-utc"])


class StatusTests(OnDemandTestCase):
    def test_missing_status_when_no_job_or_archive_report(self):
        client = TestClient(_app())

        response = client.get(f"/api/reader/investigations/status/{_article_id()}",
                              params={"date": DATE})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "missing"})

    def test_archived_report_is_complete_without_a_job(self):
        with patch.object(reader_on_demand, "find_investigation_report",
                          return_value=REPORT):
            client = TestClient(_app())
            response = client.get(f"/api/reader/investigations/status/{_article_id()}",
                                  params={"date": DATE})

        self.assertEqual(response.json(), {"status": "complete", "report": _with_prompt(REPORT)})

    def test_registry_job_wins_over_the_archive(self):
        key = f"{DATE}:{_article_id()}"
        self.jobs[key] = {"status": "running", "story": {}}
        with patch.object(reader_on_demand, "find_investigation_report",
                          return_value=REPORT) as lookup:
            client = TestClient(_app())
            response = client.get(f"/api/reader/investigations/status/{_article_id()}",
                                  params={"date": DATE})

        self.assertEqual(response.json(), {"status": "running"})
        lookup.assert_not_called()

    def test_error_job_status_includes_reason(self):
        key = f"{DATE}:{_article_id()}"
        self.jobs[key] = {"status": "error", "story": {}, "reason": "The desk failed."}
        client = TestClient(_app())

        response = client.get(f"/api/reader/investigations/status/{_article_id()}",
                              params={"date": DATE})

        self.assertEqual(response.json(), {"status": "error", "reason": "The desk failed."})

    def test_invalid_status_requests_are_400(self):
        client = TestClient(_app())

        self.assertEqual(client.get("/api/reader/investigations/status/XYZ",
                                    params={"date": DATE}).status_code, 400)
        self.assertEqual(client.get(f"/api/reader/investigations/status/{_article_id()}",
                                    params={"date": "today"}).status_code, 400)
        self.assertEqual(client.get(f"/api/reader/investigations/status/{_article_id()}"
                                    ).status_code, 400)
        self.assertEqual(client.get(f"/api/reader/investigations/status/{_article_id()}%0A",
                                    params={"date": DATE}).status_code, 400)


class RouterTests(unittest.TestCase):
    def test_router_is_included_in_web_app(self):
        import web

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(config, "NEWSROOM_DB", os.path.join(tmp, "newsroom.db")), \
                patch.object(config, "INVESTIGATIONS_ARCHIVE_FILE", os.path.join(tmp, "archive.json")), \
                patch.object(investigations, "_grouped_cache", None), \
                TestClient(web.app) as client:
            response = client.get(f"/api/reader/investigations/status/{'f' * 20}",
                                  params={"date": "2026-01-01"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "missing")
