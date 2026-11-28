import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ArchiveDay } from "./index";
import type { Edition } from "../../../api";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

async function settle() {
  for (let tick = 0; tick < 12; tick += 1) await Promise.resolve();
  flush();
}

function stubFetch(...responses: Array<unknown | Error>) {
  const fetch = vi.fn(async (_input: string | URL | Request) => {
    const next = responses.shift();
    if (!next) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    return next as Response;
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function jsonResponse(status: number, payload: unknown, statusText = "OK"): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    json: async () => payload,
  } as unknown as Response;
}

function mount(date = "2026-11-20") {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <ArchiveDay date={date} />, container);
  return container;
}

const EDITION: Edition = {
  date: "2026-11-20",
  built_at: "2026-11-20T06:00:00+00:00",
  generation_status: "ok",
  lead: {
    headline: "Storm knocks out the east ridge",
    blurb: "Crews expect power back before dawn.",
    section: "Public Safety",
  },
  sections: [
    {
      name: "City Hall",
      articles: [
        {
          headline: "Council approves the fiber plan",
          blurb: "A 6–1 vote ends two years of debate.",
          section: "City Hall",
        },
        {
          headline: "New arrivals",
          blurb: "",
          section: "Arts & Entertainment",
          source: "seerr-library-additions",
          media_additions: ["Movie One (2026)"],
        },
      ],
    },
  ],
  investigations: [
    {
      id: "inv-1",
      headline: "Memory pressure on spark1",
      investigated_at: "2026-11-20T05:00:00+00:00",
      confidence: "high",
      status: "resolved",
    },
  ],
};

describe("ArchiveDay", () => {
  it("fetches one projection and renders the edition with investigations", async () => {
    const fetch = stubFetch(jsonResponse(200, EDITION));
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toMatch(/\/api\/reader\/archive\/2026-11-20$/);
    expect(container.querySelector(".edition-date")!.textContent).toBe("Friday, November 20, 2026");
    const headlines = [...container.querySelectorAll(".article-headline")].map((node) => node.textContent);
    expect(headlines).toContain(EDITION.lead!.headline);
    expect(headlines).toContain("Council approves the fiber plan");
    expect([...container.querySelectorAll(".article-media li")].map((li) => li.textContent))
      .toEqual(["Movie One (2026)"]);

    const investigation = container.querySelector(".investigation-card");
    expect(investigation).not.toBeNull();
    expect(investigation!.querySelector(".investigation-headline")!.textContent)
      .toBe("Memory pressure on spark1");
    const meta = investigation!.querySelector(".investigation-meta")!.textContent!;
    expect(meta).toContain("high");
    expect(meta).toContain("resolved");
    expect(meta).toContain("Nov 20");

    const fullReport = container.querySelector(".archive-full-report") as HTMLAnchorElement;
    expect(fullReport.textContent).toBe("Full operational report");
    expect(fullReport.getAttribute("href")).toBe("/archive/2026-11-20/report");
  });

  it("hides the full operational report link for a live fallback edition", async () => {
    stubFetch(jsonResponse(200, { ...EDITION, live: true }));
    const container = mount();
    await settle();

    expect(container.querySelector(".archive-full-report")).toBeNull();
    expect(container.querySelector(".edition")).not.toBeNull();
    expect(container.querySelector(".article-headline")!.textContent)
      .toBe(EDITION.lead!.headline);
  });

  it("shows a missing-edition state on 404 with a link back to the archive", async () => {
    stubFetch(jsonResponse(404, { error: "not found" }, "Not Found"));
    const container = mount("2026-01-01");
    await settle();

    const missing = container.querySelector(".archive-day-missing");
    expect(missing).not.toBeNull();
    expect(missing!.textContent).toMatch(/not found|no edition/i);
    const back = container.querySelector(".archive-day-back a") as HTMLAnchorElement;
    expect(back.getAttribute("href")).toBe("/archive");
    expect(container.querySelector(".archive-day-error")).toBeNull();
  });

  it("renders investigations whose nullable metadata fields are missing", async () => {
    stubFetch(jsonResponse(200, {
      ...EDITION,
      investigations: [
        {
          id: "inv-2",
          headline: "Missing metadata report",
          investigated_at: null as unknown as string,
          confidence: null as unknown as string,
          status: null as unknown as string,
        },
      ],
    }));
    const container = mount();
    await settle();

    expect(container.querySelector(".archive-day-error")).toBeNull();
    expect(container.querySelector(".investigation-headline")!.textContent)
      .toBe("Missing metadata report");
    expect(container.querySelector(".investigation-meta")!.textContent).toBe("");
  });

  it("shows an empty state for an edition without articles", async () => {
    stubFetch(jsonResponse(200, {
      ...EDITION,
      lead: null,
      sections: [],
      investigations: [],
    }));
    const container = mount();
    await settle();

    const empty = container.querySelector(".archive-day-empty");
    expect(empty).not.toBeNull();
    expect(empty!.textContent).toMatch(/no articles/i);
    expect((container.querySelector(".archive-full-report") as HTMLAnchorElement).getAttribute("href"))
      .toBe("/archive/2026-11-20/report");
  });

  it("shows a retryable error for server failures", async () => {
    const fetch = stubFetch(
      jsonResponse(500, { error: "boom" }, "Server Error"),
      jsonResponse(200, EDITION),
    );
    const container = mount();
    await settle();

    const error = container.querySelector(".archive-day-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("500");
    expect(error!.textContent).not.toMatch(/not found/i);

    (error!.querySelector(".archive-retry") as HTMLButtonElement).click();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".archive-day-error")).toBeNull();
    expect(container.querySelector(".edition-date")).not.toBeNull();
  });

  it("shows a loading state while the projection is pending", async () => {
    const { promise } = Promise.withResolvers<unknown>();
    vi.stubGlobal("fetch", vi.fn(() => promise));
    const container = mount();
    await settle();

    expect(container.querySelector(".archive-day-loading")).not.toBeNull();
    expect(container.querySelector(".edition")).toBeNull();
  });
});
