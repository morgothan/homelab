import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import CurrentPage from "./current";
import type { CurrentResponse } from "../api";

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
  dispose = render(() => <CurrentPage />, container);
  return container;
}

const CURRENT: CurrentResponse = {
  edition: {
    date: "2026-11-27",
    built_at: "2026-11-27T12:00:00+00:00",
    generation_status: "ok",
    live: true,
    lead: { headline: "Rolling Lead", blurb: "Rolling blurb", section: "Weather" },
    sections: [
      {
        name: "City Hall",
        articles: [{ headline: "Rolling Second", blurb: "Second blurb", section: "City Hall" }],
      },
    ],
    investigations: [],
  },
  built_at: "2026-11-27T12:00:00+00:00",
  refresh_interval: 900,
};

describe("CurrentPage", () => {
  it("fetches the rolling report once and renders its edition", async () => {
    const fetch = stubFetch(CURRENT);
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toMatch(/\/api\/reader\/current$/);
    expect(container.querySelector(".edition-date")!.textContent)
      .toBe("Friday, November 27, 2026");
    const headlines = [...container.querySelectorAll(".article-headline")]
      .map((node) => node.textContent);
    expect(headlines).toEqual(["Rolling Lead", "Rolling Second"]);
    expect(container.querySelector(".edition-stale")).toBeNull();
    expect(container.querySelector(".current-built")!.textContent)
      .toBe("Last built 2026-11-27 12:00 UTC");
  });

  it("renders rolling headlines as plain text, not archive links", async () => {
    stubFetch(CURRENT);
    const container = mount();
    await settle();

    expect(container.querySelectorAll("a.article-headline")).toHaveLength(0);
    const headlines = [...container.querySelectorAll(".article-headline")];
    expect(headlines.every((node) => node.tagName === "SPAN")).toBe(true);
    expect(headlines.map((node) => node.textContent)).toEqual(["Rolling Lead", "Rolling Second"]);
  });

  it("flags a rolling edition whose generation status is not ok", async () => {
    stubFetch({
      ...CURRENT,
      edition: { ...CURRENT.edition!, generation_status: "stale" },
    });
    const container = mount();
    await settle();

    const stale = container.querySelector(".edition-stale");
    expect(stale).not.toBeNull();
    expect(stale!.textContent).toContain("stale");
  });

  it("refreshes after the interval the report advertises", async () => {
    const fetch = stubFetch(CURRENT, CURRENT);
    mount();
    await settle();
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(899_999);
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("falls back to 15 minutes when the interval is missing", async () => {
    const fetch = stubFetch(
      { ...CURRENT, refresh_interval: 0 },
      { ...CURRENT, refresh_interval: 0 },
    );
    mount();
    await settle();

    await vi.advanceTimersByTimeAsync(900_000);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("shows an empty state when no rolling edition has been built", async () => {
    stubFetch({ edition: null, built_at: "", refresh_interval: 900 });
    const container = mount();
    await settle();

    const empty = container.querySelector(".current-empty");
    expect(empty).not.toBeNull();
    expect(empty!.textContent).toMatch(/no rolling edition/i);
    expect(container.querySelector(".edition")).toBeNull();
  });

  it("shows a retryable error for server failures", async () => {
    const fetch = stubFetch(
      jsonResponse(500, { error: "boom" }, "Server Error"),
      CURRENT,
    );
    const container = mount();
    await settle();

    const error = container.querySelector(".current-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("500");

    (error!.querySelector(".current-retry") as HTMLButtonElement).click();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".current-error")).toBeNull();
    expect(container.querySelector(".edition-date")).not.toBeNull();
  });

  it("keeps the rendered edition when a background refresh fails", async () => {
    const fetch = stubFetch(CURRENT, new Error("poll failed"));
    const container = mount();
    await settle();
    expect(container.querySelector(".edition-date")).not.toBeNull();

    await vi.advanceTimersByTimeAsync(900_000);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".current-error")).toBeNull();
    expect(container.querySelector(".edition-date")).not.toBeNull();
  });
});
