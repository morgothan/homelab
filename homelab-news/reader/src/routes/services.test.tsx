import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ServicesPage from "./services";
import { navHref } from "../config";
import type { ServicesResponse } from "../api";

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
  dispose = render(() => <ServicesPage />, container);
  return container;
}

const SERVICES: ServicesResponse = {
  services: [
    { name: "plex", count: 1 },
    { name: "traefik", count: 5 },
    { name: "lab monitor", count: 2 },
  ],
};

describe("ServicesPage", () => {
  it("fetches services and orders rows by count descending with timeline links", async () => {
    const fetch = stubFetch(jsonResponse(SERVICES));
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe("/api/reader/services");

    const links = [...container.querySelectorAll(".service-link")];
    expect(links.map((link) => link.querySelector(".service-name")!.textContent))
      .toEqual(["traefik", "lab monitor", "plex"]);
    expect(links.map((link) => link.querySelector(".service-count")!.textContent))
      .toEqual(["5 events", "2 events", "1 event"]);
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      navHref("/service/traefik"),
      navHref("/service/lab%20monitor"),
      navHref("/service/plex"),
    ]);
  });

  it("renders an empty state when the ledger has no services", async () => {
    stubFetch(jsonResponse({ services: [] }));
    const container = mount();
    await settle();

    expect(container.querySelector(".services-empty")!.textContent)
      .toBe("No operational events recorded yet.");
    expect(container.querySelector(".service-link")).toBeNull();
  });

  it("refreshes the ledger hourly", async () => {
    const fetch = stubFetch(jsonResponse(SERVICES), jsonResponse(SERVICES));
    const container = mount();
    await settle();

    await vi.advanceTimersByTimeAsync(3_600_000);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".service-link")).not.toBeNull();
  });
});
