import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SearchPage } from "./search";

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

/** Fetch stub whose calls resolve only when the test says so. */
function deferredFetch() {
  const calls: Array<{ url: string; signal: AbortSignal | null | undefined; resolve: (value: Response) => void }> = [];
  const fetch = vi.fn((input: string | URL | Request, init?: RequestInit) => {
    const { promise, resolve } = Promise.withResolvers<Response>();
    calls.push({ url: String(input), signal: init?.signal, resolve });
    return promise;
  });
  vi.stubGlobal("fetch", fetch);
  return { fetch, calls };
}

function stubFetch(...payloads: unknown[]) {
  const fetch = vi.fn(async (input: string | URL | Request) => {
    const next = payloads.shift();
    if (next === undefined) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    return jsonResponse(next);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function mount(props: { initialQuery?: string; onQueryChange?: (query: string) => void } = {}) {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <SearchPage {...props} />, container);
  return container;
}

function type(container: HTMLElement, value: string) {
  const input = container.querySelector(".search-input") as HTMLInputElement;
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

const RESULTS = {
  query: "council",
  results: [
    {
      date: "2026-11-20",
      headline: "Council budget meeting",
      blurb: "A 6–1 vote ends two years of debate.",
      section: "City Hall",
      href: "/archive/2026-11-20",
    },
  ],
};

describe("SearchPage", () => {
  it("waits for the 250 ms debounce before fetching", async () => {
    const fetch = stubFetch(RESULTS);
    const container = mount();

    expect(container.querySelector(".search-prompt")).not.toBeNull();
    expect(container.querySelector(".search-prompt")!.textContent).toMatch(/type a query/i);

    type(container, "council");
    await vi.advanceTimersByTimeAsync(249);
    await settle();
    expect(fetch).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toMatch(/\/api\/reader\/search\?/);
    expect(fetch.mock.calls[0][0]).toContain("q=council");
  });

  it("seeds the input and fetches immediately from a URL query", async () => {
    const fetch = stubFetch({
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
    });
    const container = mount({ initialQuery: "traefik" });
    await settle();

    expect((container.querySelector(".search-input") as HTMLInputElement).value).toBe("traefik");
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toContain("q=traefik");
    expect([...container.querySelectorAll(".search-result-headline")].map((node) => node.textContent))
      .toEqual(["Traefik routing review"]);
  });

  it("reports a typed query back to the route after the debounce settles", async () => {
    stubFetch(RESULTS);
    const changes: string[] = [];
    const container = mount({ onQueryChange: (query) => changes.push(query) });

    type(container, "  council  ");
    await vi.advanceTimersByTimeAsync(250);
    await settle();

    expect(changes).toEqual(["council"]);
  });

  it("renders results from a slow real-shaped response", async () => {
    const payload = {
      query: "traefik",
      results: [
        {
          date: "2026-11-25",
          headline: "Slow Traefik result",
          blurb: "Landed after a delay.",
          section: "Public Works",
          href: "/archive/2026-11-25",
        },
      ],
    };
    const fetch = vi.fn((_input: string | URL | Request, init?: RequestInit) => {
      const { promise, resolve, reject } = Promise.withResolvers<Response>();
      const timeout = setTimeout(() => resolve(jsonResponse(payload)), 1500);
      init?.signal?.addEventListener("abort", () => {
        clearTimeout(timeout);
        reject(new DOMException("Aborted", "AbortError"));
      });
      return promise;
    });
    vi.stubGlobal("fetch", fetch);

    const container = mount({ initialQuery: "traefik" });
    await settle();
    expect(container.querySelector(".search-loading")).not.toBeNull();
    expect(container.querySelector(".search-result")).toBeNull();

    await vi.advanceTimersByTimeAsync(1499);
    await settle();
    expect(container.querySelector(".search-result")).toBeNull();

    await vi.advanceTimersByTimeAsync(1);
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(container.querySelector(".search-loading")).toBeNull();
    expect([...container.querySelectorAll(".search-result-headline")].map((node) => node.textContent))
      .toEqual(["Slow Traefik result"]);
  });

  it("renders results with headline, blurb, section, date, and a day link", async () => {
    stubFetch(RESULTS);
    const container = mount();

    type(container, "council");
    await vi.advanceTimersByTimeAsync(250);
    await settle();

    const results = container.querySelectorAll(".search-result");
    expect(results).toHaveLength(1);
    const link = results[0].querySelector(".search-result-headline") as HTMLAnchorElement;
    expect(link.textContent).toBe("Council budget meeting");
    expect(link.getAttribute("href")).toBe("/archive/2026-11-20");
    expect(results[0].querySelector(".search-result-blurb")!.textContent)
      .toBe("A 6–1 vote ends two years of debate.");
    expect(results[0].querySelector(".search-result-section")!.textContent).toBe("City Hall");
    expect(results[0].querySelector(".search-result-date")!.textContent).toBe("Nov 20");
  });

  it("aborts the stale request and ignores its late results", async () => {
    const { calls } = deferredFetch();
    const container = mount();

    type(container, "alpha");
    await vi.advanceTimersByTimeAsync(250);
    await settle();
    expect(calls).toHaveLength(1);
    expect(calls[0].signal?.aborted).toBe(false);
    expect(container.querySelector(".search-loading")).not.toBeNull();

    type(container, "beta");
    await vi.advanceTimersByTimeAsync(250);
    await settle();
    expect(calls).toHaveLength(2);
    expect(calls[0].signal?.aborted).toBe(true);
    expect(calls[1].signal?.aborted).toBe(false);
    expect(calls[1].url).toContain("q=beta");

    calls[0].resolve(jsonResponse({
      query: "alpha",
      results: [{ date: "2026-01-01", headline: "Alpha stale", blurb: "", section: "City Hall", href: "/archive/2026-01-01" }],
    }));
    calls[1].resolve(jsonResponse({
      query: "beta",
      results: [{ date: "2026-11-20", headline: "Beta fresh", blurb: "", section: "City Hall", href: "/archive/2026-11-20" }],
    }));
    await settle();

    const headlines = [...container.querySelectorAll(".search-result-headline")].map((node) => node.textContent);
    expect(headlines).toEqual(["Beta fresh"]);
  });

  it("shows no results state for an empty result set", async () => {
    stubFetch({ query: "zzz", results: [] });
    const container = mount();

    type(container, "zzz");
    await vi.advanceTimersByTimeAsync(250);
    await settle();

    const empty = container.querySelector(".search-empty");
    expect(empty).not.toBeNull();
    expect(empty!.textContent).toContain("zzz");
  });

  it("does not fetch for an empty or whitespace query", async () => {
    const fetch = stubFetch(RESULTS);
    const container = mount();

    type(container, "   ");
    await vi.advanceTimersByTimeAsync(250);
    await settle();

    expect(fetch).not.toHaveBeenCalled();
    expect(container.querySelector(".search-prompt")).not.toBeNull();
  });

  it("shows an error state that retries the current query", async () => {
    const fetch = stubFetch(new Error("search failed"), RESULTS);
    const container = mount();

    type(container, "council");
    await vi.advanceTimersByTimeAsync(250);
    await settle();

    const error = container.querySelector(".search-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("search failed");

    (error!.querySelector(".search-retry") as HTMLButtonElement).click();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".search-error")).toBeNull();
    expect(container.querySelectorAll(".search-result")).toHaveLength(1);
  });
});
