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
    const headlines = [...container.querySelectorAll(".article-headline")]
      .map((node) => node.textContent);
    expect(headlines).toEqual(["Wire Lead", "Wire Second", "Wire Third"]);
    expect(container.querySelector(".edition-lead .article-headline")!.textContent).toBe("Wire Lead");
    expect(container.querySelector(".edition-lead .article-kicker")!.textContent).toBe("Lead Story");
    expect([...container.querySelectorAll(".wire-alert")].map((node) => node.textContent))
      .toEqual(["Disk almost full", "lab-monitor: LXC down"]);
    expect(container.querySelector(".wire-checked")!.textContent)
      .toBe("Last checked 2026-11-27 10:30 UTC");
  });

  it("groups sources into attention blocks and an up-to-date list", async () => {
    stubFetch(WIRE);
    const container = mount();
    await settle();

    expect(container.querySelector(".wire-status-summary")!.textContent)
      .toBe("3 sources checked at 10:30 · 1 failed · 1 with updates · 1 up to date");
    expect([...container.querySelectorAll(".wire-panel-subtitle")].map((node) => node.textContent))
      .toEqual(["Needs Attention", "Image Updates", "Up to Date"]);

    const blocks = [...container.querySelectorAll(".wire-status-block")];
    expect(blocks).toHaveLength(3);

    const [errorBlock, updateBlock] = blocks;
    expect(errorBlock.querySelector(".wire-status-name")!.textContent).toBe("Plex");
    expect(errorBlock.querySelector(".wire-status-time")!.textContent).toBe("09:00");
    expect(errorBlock.querySelector(".wire-status-failure")!.textContent)
      .toBe("⚠ check failed: connection timed out");

    expect(updateBlock.querySelector(".wire-status-name")!.textContent).toBe("AdGuard Home");
    expect(updateBlock.querySelector(".wire-status-time")!.textContent).toBe("10:00");
    const row = updateBlock.querySelector(".wire-update-row")!;
    expect(row.querySelector(".wire-update-pkg")!.textContent).toBe("adguardhome");
    expect(row.querySelector(".wire-update-ver")!.textContent).toBe("0.107.60");

    const clearItems = [...container.querySelectorAll(".wire-clear-list li")];
    expect(clearItems).toHaveLength(1);
    expect(clearItems[0].textContent).toContain("Traefik");
    expect(clearItems[0].querySelector(".wire-clear-mark")!.textContent).toBe("✓");
  });

  it("shows Updates Available without a failure count when no source errored", async () => {
    stubFetch({
      ...WIRE,
      sources: [
        WIRE.sources[0],
        { label: "Traefik", status: "current", ts: "", updates: [], error: "" },
      ],
    });
    const container = mount();
    await settle();

    expect(container.querySelector(".wire-status-summary")!.textContent)
      .toBe("2 sources checked at 10:30 · 1 with updates · 1 up to date");
    expect([...container.querySelectorAll(".wire-panel-subtitle")].map((node) => node.textContent))
      .toEqual(["Updates Available", "Image Updates", "Up to Date"]);
  });

  it("cycles column kickers instead of repeating the section header", async () => {
    stubFetch(WIRE);
    const container = mount();
    await settle();

    const section = container.querySelector(".edition-section")!;
    const sectionName = section.querySelector(".edition-section-name")!.textContent!;
    const kickers = [...section.querySelectorAll(".article-kicker")]
      .map((node) => node.textContent);
    expect(kickers).toEqual(["Report", "Update"]);
    expect(kickers).not.toContain(sectionName);
  });

  it("renders Docker image updates with the how-to text as a tooltip", async () => {
    stubFetch(WIRE);
    const container = mount();
    await settle();

    const label = container.querySelector(".wire-status-block .wire-docker-label")!;
    const block = label.closest(".wire-status-block")!;
    expect(label.textContent).toBe("traefik.example.invalid/mealie");
    expect(label.getAttribute("title")).toBe(WIRE.docker_updates[0].howto);
    expect(block.querySelector(".wire-docker-image")!.textContent).toBe("mealie:latest");
    expect(block.querySelector(".wire-update-ver")!.textContent).toBe("→ v3.1");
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
    expect(container.querySelector(".article-headline")).not.toBeNull();
  });
});
