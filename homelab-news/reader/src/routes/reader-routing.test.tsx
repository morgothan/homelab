import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { createRouter, memoryHistory } from "@solidjs/router";
import { fileRoutes } from "@solidjs/router/fs";
import { pageRoutes } from "virtual:file-routes";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ArchiveIndexResponse, Edition } from "../api";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function settle(ticks = 30) {
  for (let tick = 0; tick < ticks; tick += 1) await Promise.resolve();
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

/** Render the real manifest router at URL, below the production base prefix. */
function renderAt(url: string, responses: unknown[]) {
  const fetch = vi.fn(async (_input: string | URL | Request, _init?: RequestInit) => {
    const next = responses.shift();
    if (next === undefined) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    return jsonResponse(next);
  });
  vi.stubGlobal("fetch", fetch);
  const history = memoryHistory(url);
  const Router = createRouter({
    routes: fileRoutes(pageRoutes),
    history,
    base: "/reader/",
  });
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <Router>{(props) => props.children}</Router>, container);
  return { container, fetch, history };
}

function type(container: HTMLElement, value: string) {
  const input = container.querySelector(".search-input") as HTMLInputElement;
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

const INDEX: ArchiveIndexResponse = {
  months: [
    {
      month: "2026-11",
      label: "November 2026",
      editions: [{ date: "2026-11-25", headline: "Traefik rules reloaded", article_count: 3 }],
    },
  ],
};

const DAY: Edition = {
  date: "2026-11-25",
  built_at: "2026-11-25T06:00:00+00:00",
  generation_status: "ok",
  lead: { headline: "Traefik rules reloaded", blurb: "Edge routes settled.", section: "City Hall" },
  sections: [],
  investigations: [],
};

const SEARCH = {
  query: "traefik",
  results: [
    {
      date: "2026-11-25",
      headline: "Traefik routing review",
      blurb: "Rules reloaded.",
      section: "City Hall",
      href: "/archive/2026-11-25",
    },
  ],
};

describe("reader filesystem routing", () => {
  it("renders the month index at /reader/archive", async () => {
    const { container, fetch } = renderAt("/reader/archive", [INDEX]);
    await vi.waitFor(() => expect(container.querySelector(".archive-month-label")).not.toBeNull());
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toContain("/api/reader/archive");
    expect([...container.querySelectorAll(".archive-month-label")].map((node) => node.textContent))
      .toEqual(["November 2026"]);
    expect(container.querySelector(".archive-day-link")).not.toBeNull();
    expect(container.querySelector(".page-404")).toBeNull();
  });

  it("renders the day edition at /reader/archive/2026-11-25, not the index", async () => {
    const { container, fetch } = renderAt("/reader/archive/2026-11-25", [DAY]);
    await vi.waitFor(() => expect(container.querySelector(".edition-date")).not.toBeNull());
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toContain("/api/reader/archive/2026-11-25");
    expect(container.querySelector(".edition-date")!.textContent).toBe(
      "Wednesday, November 25, 2026",
    );
    expect([...container.querySelectorAll(".article-headline")].map((node) => node.textContent))
      .toContain("Traefik rules reloaded");
    expect(container.querySelector(".archive-months")).toBeNull();
    expect(container.querySelector(".page-404")).toBeNull();
  });

  it("renders the operational report at /reader/archive/2026-11-25/report", async () => {
    const report = {
      date: "2026-11-25",
      docker: { issues: [], analysis: "" },
      loki: { issues: [], analysis: "" },
      bans: { cf: [], cs: [], cs_total: 0, has_more: false },
    };
    const { container, fetch } = renderAt("/reader/archive/2026-11-25/report", [report]);
    await vi.waitFor(() => expect(container.querySelector(".report-card")).not.toBeNull());
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toContain("/api/reader/archive/2026-11-25/report");
    expect(container.textContent).toContain("Docker Container Logs");
    expect(container.querySelector(".edition-date")).toBeNull();
  });
});

describe("search route query string", () => {
  it("fetches from ?q= on mount and replaces the URL as queries settle", async () => {
    const { container, fetch, history: adapter } = renderAt("/reader/search?q=traefik", [SEARCH]);
    await vi.waitFor(() =>
      expect(container.querySelector(".search-result-headline")).not.toBeNull(),
    );

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toContain("q=traefik");
    expect((container.querySelector(".search-input") as HTMLInputElement).value).toBe("traefik");
    expect(container.querySelector(".search-result-headline")!.textContent)
      .toBe("Traefik routing review");

    type(container, "budget");
    await vi.waitFor(() => expect(adapter.get()).toContain("q=budget"), { timeout: 2000 });
    await settle();

    expect(fetch.mock.calls.at(-1)![0]).toContain("q=budget");

    // A replace rewrites the current entry, so back has nowhere older to go.
    adapter.go(-1);
    await settle();
    expect(adapter.get()).toContain("q=budget");
  });
});
