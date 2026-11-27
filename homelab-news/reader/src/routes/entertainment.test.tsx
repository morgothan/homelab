import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import EntertainmentPage from "./entertainment";
import type { EntertainmentResponse } from "../api";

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

function jsonResponse(status: number, payload: unknown, statusText = "OK"): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    json: async () => payload,
  } as unknown as Response;
}

function stubFetch(...responses: Array<unknown | Error>) {
  const fetch = vi.fn(async (_input: string | URL | Request) => {
    const next = responses.shift();
    if (!next) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    if (typeof next === "object" && next !== null && "status" in next) return next as Response;
    return jsonResponse(200, next);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <EntertainmentPage />, container);
  return container;
}

const ENTERTAINMENT: EntertainmentResponse = {
  refreshed_at: "2026-11-27T09:00:00+00:00",
  additions: [
    { title: "Alpha Movie", href: "https://example.invalid/alpha" },
    { title: "Beta Show", href: "/media/beta" },
    { title: "Gamma", href: null },
  ],
  library_scan: {
    generated_at: "2026-11-27T08:00:00+00:00",
    confirmed_dupes: [
      {
        series: "Beta Show",
        episodes: [
          { season: 1, episode: 2, title: "Ep Two", path: "/media/beta/ep2" },
          { season: 1, episode: 2, title: "Ep Two", path: "/media/beta/ep2" },
        ],
      },
    ],
    lang_flags: [
      {
        series: "Beta Show",
        season: 1,
        episode: 2,
        title: "Ep Two",
        expected_lang: "en",
        actual_lang: "de",
        path: "/media/beta/ep2",
      },
    ],
  },
};

describe("EntertainmentPage", () => {
  it("fetches entertainment once and renders additions with base-aware links", async () => {
    const fetch = stubFetch(ENTERTAINMENT);
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toMatch(/\/api\/reader\/entertainment$/);

    const additions = [...container.querySelectorAll(".media-addition")];
    expect(additions).toHaveLength(3);
    expect(additions[0].querySelector("a")!.textContent).toBe("Alpha Movie");
    expect(additions[0].querySelector("a")!.getAttribute("href")).toBe("https://example.invalid/alpha");
    expect(additions[1].querySelector("a")!.getAttribute("href")).toBe("/media/beta");
    expect(additions[2].querySelector("a")).toBeNull();
    expect(additions[2].textContent!.trim()).toBe("Gamma");
  });

  it("renders duplicate groups and wrong-language files with counts", async () => {
    stubFetch(ENTERTAINMENT);
    const container = mount();
    await settle();

    const scan = container.querySelector(".library-scan")!;
    expect(scan.querySelector(".library-scan-meta")!.textContent)
      .toBe("last scanned 2026-11-27T08:00:00+00:00");

    const sectionNames = [...scan.querySelectorAll(".scan-section-name")]
      .map((node) => node.textContent);
    expect(sectionNames).toEqual([
      "Duplicate-Content Episodes — 1 group",
      "Wrong Audio-Language Episodes — 1 file",
    ]);

    const dupes = [...scan.querySelectorAll(".scan-dupe")];
    expect(dupes).toHaveLength(1);
    expect(dupes[0].querySelector(".scan-dupe-series")!.textContent).toBe("Beta Show");
    expect(dupes[0].querySelector(".scan-dupe-episodes")!.textContent)
      .toBe("S01E02 “Ep Two”");
    // The same path from both copies appears once.
    expect([...dupes[0].querySelectorAll(".scan-path")].map((node) => node.textContent))
      .toEqual(["/media/beta/ep2"]);

    const langs = [...scan.querySelectorAll(".scan-lang")];
    expect(langs).toHaveLength(1);
    expect(langs[0].querySelector(".scan-lang-label")!.textContent)
      .toBe("Beta Show S01E02");
    expect(langs[0].querySelector(".scan-lang-detail")!.textContent)
      .toBe("“Ep Two” — expected en, found de");
    expect(langs[0].querySelector(".scan-path")!.textContent).toBe("/media/beta/ep2");
  });

  it("reports clean duplicate and language sections", async () => {
    stubFetch({
      ...ENTERTAINMENT,
      library_scan: {
        generated_at: "2026-11-27T08:00:00+00:00",
        confirmed_dupes: [],
        lang_flags: [],
      },
    });
    const container = mount();
    await settle();

    const emptyStates = [...container.querySelectorAll(".scan-empty")]
      .map((node) => node.textContent);
    expect(emptyStates).toEqual(["✓ None found.", "✓ None found."]);
    expect(container.querySelector(".scan-dupe")).toBeNull();
    expect(container.querySelector(".scan-lang")).toBeNull();
  });

  it("shows empty states when nothing has been added and no scan has run", async () => {
    stubFetch({ refreshed_at: "", additions: [], library_scan: null });
    const container = mount();
    await settle();

    expect(container.querySelector(".media-additions-empty")!.textContent)
      .toMatch(/no new media added/i);
    expect(container.querySelector(".library-scan-empty")!.textContent)
      .toMatch(/no scan has run/i);
  });

  it("refreshes hourly", async () => {
    const fetch = stubFetch(ENTERTAINMENT, ENTERTAINMENT);
    mount();
    await settle();
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(3_599_999);
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("shows a retryable error for server failures", async () => {
    const fetch = stubFetch(
      jsonResponse(500, { error: "boom" }, "Server Error"),
      ENTERTAINMENT,
    );
    const container = mount();
    await settle();

    const error = container.querySelector(".entertainment-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("500");

    (error!.querySelector(".entertainment-retry") as HTMLButtonElement).click();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".entertainment-error")).toBeNull();
    expect(container.querySelector(".media-addition")).not.toBeNull();
  });
});
