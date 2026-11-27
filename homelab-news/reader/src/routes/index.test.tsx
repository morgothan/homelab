import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, describe, expect, it, vi } from "vitest";
import FrontPage from "./index";
import type { Edition } from "../api";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

/** IntersectionObserver stand-in that reports visibility as soon as observed. */
class ImmediateObserver {
  callback: IntersectionObserverCallback;
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
  }
  observe(element: Element) {
    this.callback(
      [{ isIntersecting: true, target: element } as IntersectionObserverEntry],
      this as unknown as IntersectionObserver,
    );
  }
  disconnect() {}
  unobserve() {}
  takeRecords() {
    return [];
  }
  get root() {
    return null;
  }
  get rootMargin() {
    return "600px";
  }
  get thresholds() {
    return [0];
  }
}

function edition(date: string): Edition {
  return {
    date,
    built_at: `${date}T06:00:00+00:00`,
    generation_status: "ok",
    lead: { headline: `${date} lead`, blurb: "Lead blurb.", section: "City Hall" },
    sections: [],
    investigations: [],
  };
}

function stubFeed(...payloads: Array<unknown | Error>) {
  const fetch = vi.fn(async (_input: string | URL | Request, _init?: RequestInit) => {
    const next = payloads.shift();
    if (next instanceof Error) throw next;
    return { ok: true, json: async () => next ?? { editions: [], next_before: null } };
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function mount() {
  vi.stubGlobal("IntersectionObserver", ImmediateObserver);
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <FrontPage />, container);
  return container;
}

async function settle() {
  for (let tick = 0; tick < 6; tick += 1) await Promise.resolve();
  flush();
}

describe("FrontPage", () => {
  it("shows a readable empty state when there are no editions", async () => {
    stubFeed({ editions: [], next_before: null });
    const container = mount();
    await settle();

    expect(container.querySelector(".feed-empty")).not.toBeNull();
    expect(container.querySelector(".feed-empty")!.textContent).toMatch(/no editions/i);
    expect(container.querySelector(".feed-error")).toBeNull();
    expect(container.querySelector(".feed-sentinel")).toBeNull();
  });

  it("shows an error state with retry and no sentinel", async () => {
    stubFeed(new Error("reader feed unavailable"));
    const container = mount();
    await settle();

    const error = container.querySelector(".feed-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("reader feed unavailable");
    expect(error!.querySelector(".feed-retry")).not.toBeNull();
    expect(container.querySelector(".feed-empty")).toBeNull();
    expect(container.querySelector(".feed-sentinel")).toBeNull();
    // The failure and its retry sit where loading stopped, below the list.
    expect(container.querySelector(".feed-list")!.nextElementSibling).toBe(error);
  });

  it("stops polling for pages after a mid-scroll failure and retries in place", async () => {
    stubFeed(
      { editions: [edition("2026-11-27")], next_before: "2026-11-26" },
      new Error("page two failed"),
      { editions: [edition("2026-11-26")], next_before: null },
    );
    const container = mount();
    await settle();

    expect(container.querySelectorAll(".edition")).toHaveLength(1);
    const error = container.querySelector(".feed-error");
    expect(error!.textContent).toContain("page two failed");
    expect(container.querySelector(".feed-sentinel")).toBeNull();

    (error!.querySelector(".feed-retry") as HTMLButtonElement).click();
    await settle();

    expect(container.querySelector(".feed-error")).toBeNull();
    expect([...container.querySelectorAll(".edition-date")].map((node) => node.textContent))
      .toHaveLength(2);
    expect(container.querySelector(".feed-exhausted")).not.toBeNull();
    expect(container.querySelector(".feed-sentinel")).toBeNull();
  });

  it("polls the live edition every 60 seconds", async () => {
    vi.useFakeTimers();
    const fetch = stubFeed(
      { editions: [], next_before: null },
      { editions: [], next_before: null },
    );
    mount();
    await vi.advanceTimersByTimeAsync(0);
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(60_000);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][0]).toMatch(/limit=1/);
  });
});
