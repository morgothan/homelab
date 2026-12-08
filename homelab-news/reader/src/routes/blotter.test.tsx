import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import BlotterPage from "./blotter";
import type { Ban, BlotterResponse, Intel } from "../api";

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

function stubFetch(...responses: Array<unknown | Error>) {
  const fetch = vi.fn(async (_input: string | URL | Request) => {
    const next = responses.shift();
    if (next === undefined) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    return jsonResponse(next);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

class FakeObserver {
  static instances: FakeObserver[] = [];
  callback: IntersectionObserverCallback;
  elements: Element[] = [];
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
    FakeObserver.instances.push(this);
  }
  observe(element: Element) {
    this.elements.push(element);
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
  fire(isIntersecting: boolean) {
    this.callback(
      this.elements.map((target) => ({ isIntersecting, target }) as IntersectionObserverEntry),
      this as unknown as IntersectionObserver,
    );
  }
}

function installObserver() {
  FakeObserver.instances = [];
  vi.stubGlobal("IntersectionObserver", FakeObserver);
}

function latestObserver(): FakeObserver {
  return FakeObserver.instances.at(-1)!;
}

function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <BlotterPage />, container);
  return container;
}

function openCs(container: HTMLElement) {
  const toggle = container.querySelector(".blotter-cs-toggle") as HTMLButtonElement;
  toggle.click();
}

function ban(partial: Partial<Ban> & { ip: string }): Ban {
  return {
    banned_since: "2026-11-27T09:00:00+00:00",
    expires_at: "2026-11-28T09:00:00+00:00",
    blocked_for: "24h",
    expires_in: "20h",
    hit_count: 0,
    paths: [],
    category: "crowdsec",
    ...partial,
  };
}

const CF: Ban = ban({
  ip: "198.51.100.10",
  hit_count: 12,
  category: "vulnerability scan",
  blocked_for: "24h",
  expires_in: "20h",
  paths: ["/.env"],
  offense_count: 1,
});

const CS1 = ban({ ip: "203.0.113.1", expires_in: "4h", blocked_for: "4h" });
const CS2 = ban({ ip: "203.0.113.2", expires_in: "3h", blocked_for: "4h" });
const CS3 = ban({ ip: "203.0.113.3", expires_in: "2h", blocked_for: "4h" });
const CS4 = ban({ ip: "203.0.113.4", expires_in: "1h", blocked_for: "4h" });
const CS5 = ban({ ip: "203.0.113.5", expires_in: "4h", blocked_for: "4h" });
const CS6 = ban({ ip: "203.0.113.6", expires_in: "4h", blocked_for: "4h" });

const INTEL: Record<string, Intel> = {
  [CF.ip]: {
    country_code: "US",
    country: "United States",
    city: "Ashburn",
    org: "Acme Hosting",
    asn: "AS64500",
    abuse_score: 100,
    usage_type: "Data Center/Web Hosting",
    crowdsec_score: 4.5,
    crowdsec_noise: 2,
  },
};

function blotter(cs: Ban[], csTotal: number): BlotterResponse {
  return {
    cf: [CF],
    cs,
    cs_total: csTotal,
    probes: [],
    intel: INTEL,
    asn_blocks: [],
    asn_suggestions: [],
  };
}

describe("BlotterPage", () => {
  it("collapses the CrowdSec list and mounts its sentinel only when opened", async () => {
    installObserver();
    stubFetch(blotter([CS1, CS2], 4));
    const container = mount();
    await settle();

    const toggle = container.querySelector(".blotter-cs-toggle") as HTMLButtonElement;
    expect(toggle).not.toBeNull();
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(toggle.textContent).toContain("4 active · 4h");
    expect(container.querySelector(".blotter-cs .ban-row")).toBeNull();
    expect(container.querySelector(".feed-sentinel")).toBeNull();

    toggle.click();
    await settle();
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(container.querySelector(".blotter-cs-scroll")).not.toBeNull();
    expect([...container.querySelectorAll(".blotter-cs .ban-row")]).toHaveLength(2);
    expect(container.querySelector(".blotter-cs-scroll .feed-sentinel")).not.toBeNull();
  });

  it("fetches the first page and renders CF and CS rows with the active total", async () => {
    installObserver();
    const fetch = stubFetch(blotter([CS1, CS2], 4));
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe("/api/reader/blotter?offset=0&limit=50");

    expect(container.querySelector(".blotter-summary")!.textContent)
      .toBe("5 active bans · 1 cf-fail2ban · 4 CrowdSec");

    openCs(container);
    await settle();

    const cfRows = [...container.querySelectorAll(".blotter-cf .ban-row")];
    expect(cfRows).toHaveLength(1);
    expect(cfRows[0].querySelector(".ban-ip")!.textContent).toBe(CF.ip);
    expect(cfRows[0].querySelector(".ban-hits")!.textContent).toBe("×12");

    const csRows = [...container.querySelectorAll(".blotter-cs .ban-row")];
    expect(csRows.map((row) => row.querySelector(".ban-ip")!.textContent))
      .toEqual([CS1.ip, CS2.ip]);
    expect(container.querySelector(".feed-sentinel")).not.toBeNull();
    expect(container.querySelector(".blotter-cs .ban-hits")).toBeNull();
  });

  it("loads the next CS page from the sentinel without duplicates and stops at the total", async () => {
    installObserver();
    const fetch = stubFetch(
      blotter([CS1, CS2], 4),
      blotter([CS3, CS4], 4),
      blotter([CS4], 4),
    );
    const container = mount();
    await settle();

    openCs(container);
    await settle();
    latestObserver().fire(true);
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][0]).toBe("/api/reader/blotter?offset=2&limit=50");
    const rows = [...container.querySelectorAll(".blotter-cs .ban-row")];
    expect(rows.map((row) => row.querySelector(".ban-ip")!.textContent))
      .toEqual([CS1.ip, CS2.ip, CS3.ip, CS4.ip]);

    // Exhausted: the sentinel is gone and further intersections do not fetch.
    expect(container.querySelector(".blotter-cs .feed-sentinel")).toBeNull();
    latestObserver().fire(true);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("deduplicates CS rows when pages overlap", async () => {
    installObserver();
    stubFetch(blotter([CS1, CS2], 4), blotter([CS2, CS3], 4));
    const container = mount();
    await settle();

    openCs(container);
    await settle();
    latestObserver().fire(true);
    await settle();

    const ips = [...container.querySelectorAll(".blotter-cs .ban-row .ban-ip")]
      .map((node) => node.textContent);
    expect(ips).toEqual([CS1.ip, CS2.ip, CS3.ip]);
    expect(new Set(ips).size).toBe(ips.length);
  });

  it("keeps loaded CS rows on refresh while the total is unchanged, and resets when it changes", async () => {
    installObserver();
    const fetch = stubFetch(
      blotter([CS1, CS2], 4),
      blotter([CS3, CS4], 4),
      blotter([CS2, CS3], 4),
      blotter([CS1, CS2], 6),
    );
    const container = mount();
    await settle();
    openCs(container);
    await settle();
    latestObserver().fire(true);
    await settle();
    expect(container.querySelectorAll(".blotter-cs .ban-row")).toHaveLength(4);

    await vi.advanceTimersByTimeAsync(60_000);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(container.querySelectorAll(".blotter-cs .ban-row")).toHaveLength(4);
    expect([...container.querySelectorAll(".blotter-cs .ban-ip")].map((node) => node.textContent))
      .toEqual([CS1.ip, CS2.ip, CS3.ip, CS4.ip]);

    await vi.advanceTimersByTimeAsync(60_000);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(4);
    expect([...container.querySelectorAll(".blotter-cs .ban-ip")].map((node) => node.textContent))
      .toEqual([CS1.ip, CS2.ip]);
    expect(container.querySelector(".blotter-summary")!.textContent)
      .toBe("7 active bans · 1 cf-fail2ban · 6 CrowdSec");
  });

  it("uses singular wording, and no sentinel, when nothing is paged", async () => {
    installObserver();
    stubFetch(blotter([], 0));
    const container = mount();
    await settle();

    expect(container.querySelector(".blotter-summary")!.textContent)
      .toBe("1 active ban · 1 cf-fail2ban · 0 CrowdSec");
    expect(container.querySelector(".blotter-cs .feed-sentinel")).toBeNull();
    expect(container.querySelector(".blotter-cs-error")).toBeNull();
  });

  it("gates the sentinel on page errors and retries on demand", async () => {
    installObserver();
    const fetch = stubFetch(
      blotter([CS1, CS2], 4),
      new Error("boom"),
      blotter([CS3, CS4], 4),
    );
    const container = mount();
    await settle();

    openCs(container);
    await settle();
    const observer = latestObserver();
    observer.fire(true);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".blotter-cs .feed-sentinel")).toBeNull();
    expect(container.querySelector(".blotter-cs-error")!.textContent).toContain("boom");

    // The disconnected observer cannot start a retry storm.
    observer.fire(true);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);

    (container.querySelector(".blotter-cs-error .blotter-retry") as HTMLButtonElement).click();
    await settle();
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(container.querySelector(".blotter-cs-error")).toBeNull();
    expect([...container.querySelectorAll(".blotter-cs .ban-ip")].map((node) => node.textContent))
      .toEqual([CS1.ip, CS2.ip, CS3.ip, CS4.ip]);
  });

  it("aborts an in-flight sentinel page when the total changes", async () => {
    installObserver();
    const { promise: pendingPage, resolve: release } = Promise.withResolvers<Response>();
    let calls = 0;
    const fetch = vi.fn(async (_input: string | URL | Request) => {
      calls += 1;
      if (calls === 1) return jsonResponse(blotter([CS1, CS2], 4));
      if (calls === 2) return pendingPage;
      return jsonResponse(blotter([CS5, CS6], 6));
    });
    vi.stubGlobal("fetch", fetch);
    const container = mount();
    await settle();

    openCs(container);
    await settle();
    latestObserver().fire(true);
    await settle();
    expect(calls).toBe(2);

    // Refresh reports a new total while the old page is still in flight.
    await vi.advanceTimersByTimeAsync(60_000);
    await settle();
    expect(calls).toBe(3);
    expect([...container.querySelectorAll(".blotter-cs .ban-ip")].map((node) => node.textContent))
      .toEqual([CS5.ip, CS6.ip]);

    // The stale page lands after the abort and must be discarded.
    release(jsonResponse(blotter([CS3, CS4], 4)));
    await settle();
    expect([...container.querySelectorAll(".blotter-cs .ban-ip")].map((node) => node.textContent))
      .toEqual([CS5.ip, CS6.ip]);
  });
});
