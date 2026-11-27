import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ServiceTimeline } from "./[name]";
import type { ServiceEvent, ServiceResponse } from "../../api";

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

function errorResponse(status: number, statusText: string): Response {
  return {
    ok: false,
    status,
    statusText,
    json: async () => ({ detail: "service not found" }),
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

function mount(name: string) {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <ServiceTimeline name={name} />, container);
  return container;
}

function event(index: number, partial: Partial<ServiceEvent> = {}): ServiceEvent {
  return {
    event_id: `evt-${index}`,
    service: "traefik",
    event_type: "logs.spike",
    observed_at: "2026-11-27T12:00:00+00:00",
    severity: "warn",
    source: "loki",
    attributes: {},
    ...partial,
  };
}

/** A page of 100 events, ids descending from `start` like the ledger's newest-first slice. */
function page(start: number): ServiceEvent[] {
  return Array.from({ length: 100 }, (_, offset) => event(start - offset));
}

function timeline(events: ServiceEvent[], total: number, hasMore: boolean): ServiceResponse {
  return { name: "traefik", total, events, has_more: hasMore };
}

describe("ServiceTimeline", () => {
  it("fetches the first page and renders severity, time, type, attributes, and the total", async () => {
    installObserver();
    const first = page(3199);
    first[0] = event(3199, {
      severity: "error",
      event_type: "logs.error_spike",
      attributes: { msg: "boom", empty: "", missing: null },
    });
    const fetch = stubFetch(jsonResponse(timeline(first, 3200, true)));
    const container = mount("traefik");
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe("/api/reader/service/traefik?offset=0&limit=100");
    expect(container.querySelector(".service-total")!.textContent)
      .toBe("3200 events in the last 90 days");

    const rows = [...container.querySelectorAll(".service-event")];
    expect(rows).toHaveLength(100);
    expect(rows[0].querySelector(".severity-badge")!.textContent).toBe("ERR");
    expect(rows[0].querySelector(".severity-badge")!.className).toContain("severity-error");
    expect(rows[0].querySelector(".service-event-time")!.textContent).toBe(
      "2026-11-27 12:00 UTC",
    );
    expect(rows[0].querySelector(".service-event-type")!.textContent).toBe("logs.error_spike");
    expect(rows[0].querySelector(".service-event-detail")!.textContent).toBe("msg=boom");
    expect(rows[1].querySelector(".severity-badge")!.textContent).toBe("WRN");
    expect(rows[1].querySelector(".service-event-detail")!.textContent).toBe("");
  });

  it("loads the next page from the sentinel and appends newest-first rows", async () => {
    installObserver();
    const fetch = stubFetch(
      jsonResponse(timeline(page(3199), 3200, true)),
      jsonResponse(timeline(page(3099), 3200, true)),
    );
    const container = mount("traefik");
    await settle();
    expect(container.querySelectorAll(".service-event")).toHaveLength(100);

    latestObserver().fire(true);
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][0]).toBe("/api/reader/service/traefik?offset=100&limit=100");
    expect(container.querySelectorAll(".service-event")).toHaveLength(200);
    expect(container.querySelector(".service-total")!.textContent)
      .toBe("3200 events in the last 90 days");
    expect(container.querySelector(".feed-sentinel")).not.toBeNull();
  });

  it("deduplicates overlapping pages and stops when has_more is false", async () => {
    installObserver();
    const a = event(3, { event_type: "ban" });
    const b = event(2, { event_type: "error", severity: "error" });
    const c = event(1, { event_type: "info", severity: "info" });
    const fetch = stubFetch(
      jsonResponse(timeline([a, b], 3, true)),
      jsonResponse(timeline([b, c], 3, false)),
    );
    const container = mount("traefik");
    await settle();
    expect([...container.querySelectorAll(".service-event-type")].map((node) => node.textContent))
      .toEqual(["ban", "error"]);

    latestObserver().fire(true);
    await settle();

    expect([...container.querySelectorAll(".service-event-type")].map((node) => node.textContent))
      .toEqual(["ban", "error", "info"]);
    expect(container.querySelector(".feed-sentinel")).toBeNull();

    latestObserver().fire(true);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("shows a 404 state for a service with no events", async () => {
    installObserver();
    stubFetch(errorResponse(404, "Not Found"));
    const container = mount("nope");
    await settle();

    const missing = container.querySelector(".service-missing");
    expect(missing).not.toBeNull();
    expect(missing!.textContent).toContain("Service not found.");
    expect(missing!.textContent).toContain("nope");
    expect(container.querySelector(".service-event")).toBeNull();
    expect(container.querySelector(".service-error")).toBeNull();
  });

  it("refreshes the first page hourly", async () => {
    installObserver();
    const fetch = stubFetch(
      jsonResponse(timeline(page(3199), 3200, true)),
      jsonResponse(timeline(page(3199), 3200, true)),
    );
    const container = mount("traefik");
    await settle();

    await vi.advanceTimersByTimeAsync(3_600_000);
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][0]).toBe("/api/reader/service/traefik?offset=0&limit=100");
    expect(container.querySelectorAll(".service-event")).toHaveLength(100);
  });
});
