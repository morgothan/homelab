import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import TrendsPage from "./trends";
import { navHref } from "../config";
import type { TrendsResponse } from "../api";

let dispose: (() => void) | undefined;

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function settle() {
  await vi.advanceTimersByTimeAsync(0);
  flush();
}

function jsonResponse(payload: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    json: async () => payload,
  } as unknown as Response;
}

function stubFetch(...responses: Response[]) {
  const fetch = vi.fn(async (_input: string | URL | Request) => {
    const next = responses.shift();
    if (next === undefined) throw new Error("unexpected fetch");
    return next;
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <TrendsPage />, container);
  return container;
}

const TRENDS: TrendsResponse = {
  intelligence: {
    overview: "Infrastructure noise is concentrating around the edge.",
    generated_at: "2026-11-27T00:00:00+00:00",
    archive_range: { editions: 30 },
    measurements: {
      "7d": {
        editions: 7,
        articles: 21,
        operational_events: 14,
        top_sections: [{ section: "City Hall", articles: 12 }],
        top_services: [{ service: "traefik", events: 9 }],
      },
      "30d": {
        editions: 30,
        articles: 96,
        operational_events: 51,
        top_sections: [{ section: "Public Safety", articles: 40 }],
        top_services: [{ service: "adguard", events: 22 }],
      },
      "90d": {
        editions: 87,
        articles: 240,
        operational_events: 180,
        top_sections: [{ section: "Weather", articles: 88 }],
        top_services: [{ service: "plex", events: 60 }],
      },
    },
    findings: [
      {
        window: "7d",
        direction: "worsening",
        confidence: "high",
        title: "Edge scans are accelerating",
        summary: "Scan volume doubled against the previous week.",
        evidence_dates: ["2026-11-25", "2026-11-26"],
      },
    ],
    watchlist: ["TLS expiry", "disk pressure"],
  },
  periodic: {
    yearly: [
      {
        year: "2026",
        built_at: "2026-11-20T00:00:00+00:00",
        articles: [{ headline: "Annual lead", blurb: "A year in review.", section: "City Hall" }],
        ban_summary: [],
      },
    ],
    monthly: [
      {
        month: "2026-11",
        period: "November 2026",
        built_at: "2026-11-21T00:00:00+00:00",
        articles: [{ headline: "Monthly lead", blurb: "November at a glance.", section: "Weather" }],
      },
    ],
    weekly: [
      {
        period: "Week of Nov 23",
        week_start: "2026-11-23",
        built_at: "2026-11-24T00:00:00+00:00",
        articles: [{ headline: "Weekly lead", blurb: "The week's dispatches.", section: "Public Safety" }],
        ban_summary: ["22 IPs banned", "top attackers: 198.51.100.7 (env file sweep ×1162)"],
      },
    ],
  },
};

const EMPTY: TrendsResponse = {
  intelligence: null,
  periodic: { yearly: [], monthly: [], weekly: [] },
};

describe("TrendsPage", () => {
  it("fetches trends and renders intelligence, measurements, findings, watchlist, and reports", async () => {
    const fetch = stubFetch(jsonResponse(TRENDS));
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe("/api/reader/trends");

    expect(container.querySelector(".trends-overview")!.textContent)
      .toBe("Infrastructure noise is concentrating around the edge.");
    expect(container.querySelector(".trends-section-meta")!.textContent)
      .toBe("Generated 2026-11-27 00:00 UTC · 30 editions");

    const windows = [...container.querySelectorAll(".trends-measurement-window")]
      .map((node) => node.textContent);
    expect(windows).toEqual(["7d measured", "30d measured", "90d measured"]);
    expect(container.querySelector(".trends-measurement-counts")!.textContent)
      .toBe("7 editions · 21 articles");
    expect(container.querySelector(".trends-measurement-section")!.textContent)
      .toBe("Most reported: City Hall (12)");
    expect(container.querySelector(".trends-measurement-events")!.textContent)
      .toBe("14 operational events · most active: traefik (9)");

    expect(container.querySelector(".trends-finding-window")!.textContent)
      .toBe("7d · worsening");
    expect(container.querySelector(".trends-finding-confidence")!.textContent)
      .toBe("high confidence");
    expect(container.querySelector(".trends-finding-title")!.textContent)
      .toBe("Edge scans are accelerating");
    expect(container.querySelector(".trends-finding-text")!.textContent)
      .toBe("Scan volume doubled against the previous week.");
    const links = [...container.querySelectorAll(".trends-evidence-link")];
    expect(links.map((link) => link.textContent)).toEqual(["2026-11-25", "2026-11-26"]);
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      navHref("/archive/2026-11-25"),
      navHref("/archive/2026-11-26"),
    ]);

    expect([...container.querySelectorAll(".trends-watch-item")].map((node) => node.textContent))
      .toEqual(["TLS expiry", "disk pressure"]);

    expect([...container.querySelectorAll(".trend-report-label")].map((node) => node.textContent))
      .toEqual(["2026", "November 2026", "Week of Nov 23"]);
    expect([...container.querySelectorAll(".trend-article-headline")].map((node) => node.textContent))
      .toEqual(["Annual lead", "Monthly lead", "Weekly lead"]);
    expect([...container.querySelectorAll(".trend-report-bans .trend-ban-item")]
      .map((node) => node.textContent))
      .toEqual(["22 IPs banned", "top attackers: 198.51.100.7 (env file sweep ×1162)"]);
  });

  it("renders empty states when no intelligence or reports exist", async () => {
    stubFetch(jsonResponse(EMPTY));
    const container = mount();
    await settle();

    expect(container.querySelector(".trends-empty")!.textContent)
      .toContain("preparing its first long-range analysis");
    expect([...container.querySelectorAll(".trends-periodic-empty")].map((node) => node.textContent))
      .toEqual([
        "No annual reports yet.",
        "No monthly reviews yet.",
        "No weekly digests yet.",
      ]);
    expect(container.querySelector(".trend-report")).toBeNull();
  });

  it("refreshes the snapshot hourly", async () => {
    const fetch = stubFetch(jsonResponse(TRENDS), jsonResponse(TRENDS));
    const container = mount();
    await settle();
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(3_600_000);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".trends-overview")).not.toBeNull();
  });
});
