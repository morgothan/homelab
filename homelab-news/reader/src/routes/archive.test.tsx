import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, describe, expect, it, vi } from "vitest";
import ArchivePage from "./archive/index";
import type { ArchiveIndexResponse } from "../api";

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

function jsonResponse(payload: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    json: async () => payload,
  } as unknown as Response;
}

function stubFetch(...responses: Array<unknown | Error>) {
  const fetch = vi.fn(async (_input: string | URL | Request) => {
    const next = responses.shift();
    if (!next) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    if (typeof next === "object" && next !== null && "status" in next) return next as Response;
    return jsonResponse(next);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <ArchivePage />, container);
  return container;
}

const INDEX: ArchiveIndexResponse = {
  months: [
    {
      month: "2026-10",
      label: "October 2026",
      editions: [{ date: "2026-10-31", headline: "October close", article_count: 2 }],
    },
    {
      month: "2026-11",
      label: "November 2026",
      editions: [
        { date: "2026-11-20", headline: "Council budget", article_count: 3 },
        { date: "2026-11-02", headline: "Fiber vote", article_count: 1 },
      ],
    },
  ],
};

describe("ArchivePage", () => {
  it("renders months newest-first with only the newest month open", async () => {
    stubFetch(INDEX);
    const container = mount();
    await settle();

    const months = [...container.querySelectorAll(".archive-month")];
    expect(months.map((month) => month.querySelector(".archive-month-label")!.textContent))
      .toEqual(["November 2026", "October 2026"]);
    expect(months.map((month) => (month.querySelector("details") as HTMLDetailsElement).open))
      .toEqual([true, false]);
    expect(months[0].querySelector(".archive-month-count")!.textContent).toBe("2 editions");
    expect(months[1].querySelector(".archive-month-count")!.textContent).toBe("1 edition");
  });

  it("renders day rows newest-first with date, headline, story count, and day link", async () => {
    stubFetch(INDEX);
    const container = mount();
    await settle();

    const november = container.querySelectorAll(".archive-month")[0];
    const days = [...november.querySelectorAll(".archive-day")];
    expect(days.map((day) => day.querySelector(".archive-day-headline")!.textContent))
      .toEqual(["Council budget", "Fiber vote"]);
    expect(days[0].querySelector(".archive-day-date")!.textContent).toBe("Nov 20");
    expect(days[0].querySelector(".archive-day-count")!.textContent).toBe("3 stories");
    expect(days[1].querySelector(".archive-day-count")!.textContent).toBe("1 story");
    expect((days[0].querySelector(".archive-day-link") as HTMLAnchorElement).getAttribute("href"))
      .toBe("/archive/2026-11-20");
  });

  it("fetches the index once and does not fetch per month", async () => {
    const fetch = stubFetch(INDEX);
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toMatch(/\/api\/reader\/archive$/);
    expect(container.querySelectorAll(".archive-month")).toHaveLength(2);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("shows a loading state while the index is pending", async () => {
    const { promise } = Promise.withResolvers<unknown>();
    vi.stubGlobal("fetch", vi.fn(() => promise));
    const container = mount();
    await settle();

    expect(container.querySelector(".archive-loading")).not.toBeNull();
    expect(container.querySelector(".archive-months")).toBeNull();
  });

  it("shows an empty state when no editions exist", async () => {
    stubFetch({ months: [] });
    const container = mount();
    await settle();

    const empty = container.querySelector(".archive-empty");
    expect(empty).not.toBeNull();
    expect(empty!.textContent).toMatch(/no editions/i);
  });

  it("shows an error state that retries the index fetch", async () => {
    const fetch = stubFetch(new Error("archive unavailable"), INDEX);
    const container = mount();
    await settle();

    const error = container.querySelector(".archive-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("archive unavailable");
    expect(container.querySelector(".archive-months")).toBeNull();

    (error!.querySelector(".archive-retry") as HTMLButtonElement).click();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".archive-error")).toBeNull();
    expect(container.querySelectorAll(".archive-month")).toHaveLength(2);
  });
});
