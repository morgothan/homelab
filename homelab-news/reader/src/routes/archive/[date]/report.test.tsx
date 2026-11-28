import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ArchiveReportView } from "./report";
import type { ArchiveReport, Ban } from "../../../api";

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

function stubFetch(...payloads: unknown[]) {
  const fetch = vi.fn(async (_input: string | URL | Request) => {
    const next = payloads.shift();
    if (next === undefined) throw new Error("unexpected fetch");
    return {
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => next,
    } as unknown as Response;
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function ban(ip: string, source?: string): Ban {
  return {
    ip,
    banned_since: "2026-11-27 01:00",
    expires_at: "2026-11-28 01:00",
    blocked_for: "24h",
    expires_in: "3h",
    hit_count: 3,
    paths: ["/probe"],
    category: "scan",
    ...(source ? { source } : {}),
  };
}

function report(cs: Ban[], hasMore: boolean): ArchiveReport {
  return {
    date: "2026-11-27",
    docker: {
      issues: [{
        source: "app.example.test",
        level: "error",
        count: 4,
        message: "connection refused to db.example.test",
        first_seen: "a",
        last_seen: "b",
      }],
      analysis: "Docker analysis text",
    },
    loki: { issues: [], analysis: "" },
    bans: { cf: [ban("198.51.100.1")], cs, cs_total: 51, has_more: hasMore },
  };
}

function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <ArchiveReportView date="2026-11-27" />, container);
  return container;
}

describe("ArchiveReportView", () => {
  it("renders the log cards with an issue and its analysis", async () => {
    stubFetch(report([], false));
    const container = mount();
    await settle();

    expect(container.textContent).toContain("Docker Container Logs");
    expect(container.textContent).toContain("Network & Syslog");
    expect(container.textContent).toContain("app.example.test");
    expect(container.textContent).toContain("connection refused to db.example.test");
    expect(container.textContent).toContain("×4");
    expect(container.textContent).toContain("AI Analysis");
    expect(container.textContent).toContain("Docker analysis text");
    expect(container.querySelector(".report-back")!.getAttribute("href"))
      .toBe("/archive/2026-11-27");
  });

  it("renders cf and cs rows and appends more on Load more", async () => {
    const first = Array.from({ length: 50 }, (_, i) => ban(`203.0.113.${i}`, "crowdsec"));
    const fetch = stubFetch(report(first, true), report([ban("203.0.113.200", "crowdsec")], false));
    const container = mount();
    await settle();

    expect(container.textContent).toContain("Police Blotter (52 active bans)");
    expect(container.querySelectorAll(".ban-row").length).toBe(51);

    const more = container.querySelector(".report-load-more") as HTMLButtonElement;
    more.click();
    await settle();

    expect(fetch.mock.calls[1][0]).toMatch(/\/archive\/2026-11-27\/report\?offset=50/);
    expect(container.querySelectorAll(".ban-row").length).toBe(52);
    expect(container.querySelector(".report-load-more")).toBeNull();
  });
});
