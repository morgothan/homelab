import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import WirePage from "./wire";
import type { WireResponse } from "../api";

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
  dispose = render(() => <WirePage />, container);
  return container;
}

const WIRE: WireResponse = {
  checked_at: "2026-11-27T10:30:00+00:00",
  articles: [
    { headline: "Wire Lead", blurb: "Lead blurb", section: "Weather" },
    { headline: "Wire Second", blurb: "Second blurb", section: "City Hall" },
    { headline: "Wire Third", blurb: "Third blurb", section: "City Hall" },
  ],
  sources: [
    {
      label: "AdGuard Home",
      status: "update_available",
      ts: "2026-11-27T10:00:00+00:00",
      updates: [{ package: "adguardhome", new_version: "0.107.60" }],
      error: "",
    },
    {
      label: "Plex",
      status: "error",
      ts: "2026-11-27T09:00:00+00:00",
      updates: [],
      error: "connection timed out",
    },
    { label: "Traefik", status: "current", ts: "", updates: [], error: "" },
  ],
  docker_updates: [
    {
      host: "traefik.example.invalid",
      container: "mealie",
      image: "mealie:latest",
      new_version: "v3.1",
      howto: "On traefik.example.invalid: ./dc.sh pull mealie && ./dc.sh up -d mealie",
    },
  ],
  alerts: ["Disk almost full", "lab-monitor: LXC down"],
};

describe("WirePage", () => {
  it("fetches the wire bulletin once and renders articles and alerts", async () => {
    const fetch = stubFetch(WIRE);
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toMatch(/\/api\/reader\/wire$/);
    const headlines = [...container.querySelectorAll(".wire-headline")]
      .map((node) => node.textContent);
    expect(headlines).toEqual(["Wire Lead", "Wire Second", "Wire Third"]);
    expect(container.querySelector(".wire-lead .wire-headline")!.textContent).toBe("Wire Lead");
    expect(container.querySelector(".wire-lead .wire-kicker")!.textContent).toBe("Lead Story");
    expect([...container.querySelectorAll(".wire-alert")].map((node) => node.textContent))
      .toEqual(["Disk almost full", "lab-monitor: LXC down"]);
    expect(container.querySelector(".wire-checked")!.textContent)
      .toBe("Last checked 2026-11-27 10:30 UTC");
  });

  it("renders error, update, and current source rows", async () => {
    stubFetch(WIRE);
    const container = mount();
    await settle();

    const rows = [...container.querySelectorAll(".wire-source")];
    expect(rows).toHaveLength(3);

    expect(rows[0].querySelector(".wire-source-label")!.textContent).toContain("AdGuard Home");
    expect(rows[0].querySelector(".wire-source-label")!.textContent).toContain("10:00");
    expect(rows[0].querySelector(".wire-source-detail")!.textContent)
      .toBe("adguardhome → 0.107.60");
    expect(rows[0].classList.contains("wire-source--update")).toBe(true);
    expect(rows[0].querySelector(".wire-source-detail")!.getAttribute("title"))
      .toBeNull();

    expect(rows[1].querySelector(".wire-source-label")!.textContent).toContain("Plex");
    expect(rows[1].querySelector(".wire-source-detail")!.textContent)
      .toBe("⚠ check failed: connection timed out");
    expect(rows[1].classList.contains("wire-source--error")).toBe(true);

    expect(rows[2].querySelector(".wire-source-label")!.textContent).toBe("Traefik");
    expect(rows[2].querySelector(".wire-source-detail")!.textContent).toBe("✓ current");
    expect(rows[2].classList.contains("wire-source--current")).toBe(true);
  });

  it("cycles column kickers instead of repeating the section header", async () => {
    stubFetch(WIRE);
    const container = mount();
    await settle();

    const section = container.querySelector(".wire-section")!;
    const sectionName = section.querySelector(".wire-section-name")!.textContent!;
    const kickers = [...section.querySelectorAll(".wire-kicker")]
      .map((node) => node.textContent);
    expect(kickers).toEqual(["Report", "Update"]);
    expect(kickers).not.toContain(sectionName);
  });

  it("renders Docker image updates with the how-to text as a tooltip", async () => {
    stubFetch(WIRE);
    const container = mount();
    await settle();

    const rows = [...container.querySelectorAll(".wire-docker")];
    expect(rows).toHaveLength(1);
    const label = rows[0].querySelector(".wire-docker-label")!;
    expect(label.textContent).toBe("traefik.example.invalid/mealie");
    expect(label.getAttribute("title")).toBe(WIRE.docker_updates[0].howto);
    expect(rows[0].querySelector(".wire-docker-image")!.textContent)
      .toBe("mealie:latest → v3.1");
  });

  it("refreshes the wire every hour", async () => {
    const fetch = stubFetch(WIRE, WIRE);
    mount();
    await settle();
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(3_599_999);
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("shows pending and unconfigured states when the wire desk has no data", async () => {
    stubFetch({
      checked_at: "",
      articles: [],
      sources: [],
      docker_updates: [],
      alerts: [],
    });
    const container = mount();
    await settle();

    expect(container.querySelector(".wire-pending")!.textContent)
      .toMatch(/compiling the next bulletin/i);
    expect(container.querySelector(".wire-status-empty")!.textContent)
      .toMatch(/no update data/i);
    expect(container.querySelector(".wire-alerts")).toBeNull();
  });

  it("shows a retryable error for server failures", async () => {
    const fetch = stubFetch(
      jsonResponse(500, { error: "boom" }, "Server Error"),
      WIRE,
    );
    const container = mount();
    await settle();

    const error = container.querySelector(".wire-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("500");

    (error!.querySelector(".wire-retry") as HTMLButtonElement).click();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".wire-error")).toBeNull();
    expect(container.querySelector(".wire-headline")).not.toBeNull();
  });
});
