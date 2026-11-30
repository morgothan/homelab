import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import InvestigationsPage from "./index";
import type {
  InvestigationGroup,
  InvestigationGroupSummary,
  InvestigationReport,
  InvestigationsResponse,
} from "../../api";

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
  dispose = render(() => <InvestigationsPage />, container);
  return container;
}

function report(id: string, partial: Partial<InvestigationReport> = {}): InvestigationReport {
  return {
    id,
    headline: `Incident ${id}`,
    investigated_at: "2026-11-27T12:34:56+00:00",
    confidence: "high",
    status: "complete",
    finding: `Finding for ${id}`,
    impact: `Impact for ${id}`,
    evidence: [`evidence ${id}`],
    alternatives: [`alternative ${id}`],
    next_checks: [`check ${id}`],
    limitations: `Limitations for ${id}`,
    triage_reason: `Triage reason for ${id}`,
    ...partial,
  };
}

function summary(id: string, partial: Partial<InvestigationReport> = {}) {
  return report(id, partial);
}

function groupSummary(
  groupId: string,
  count: number,
  latest: InvestigationReport,
): InvestigationGroupSummary {
  return {
    group_id: groupId,
    count,
    latest: {
      id: latest.id,
      headline: latest.headline,
      investigated_at: latest.investigated_at,
      confidence: latest.confidence,
      status: latest.status,
    },
  };
}

function listResponse(total: number, groups: InvestigationGroupSummary[]): InvestigationsResponse {
  return { total, groups };
}

function groupResponse(
  groupId: string,
  count: number,
  reports: InvestigationReport[],
  hasMore: boolean,
): InvestigationGroup {
  return { group_id: groupId, count, reports, has_more: hasMore };
}

describe("InvestigationsPage", () => {
  it("fetches the first page of group summaries and renders counts and latest fields", async () => {
    installObserver();
    const fetch = stubFetch(
      jsonResponse(listResponse(3, [
        groupSummary("g-1", 3, summary("r-3", {
          headline: "Resolver keeps failing",
          confidence: "medium",
          investigated_at: "2026-11-27T08:05:09+00:00",
        })),
        groupSummary("g-2", 1, summary("r-2", {
          headline: "Sweeper blocked",
          confidence: "low",
          investigated_at: "2026-11-26T23:00:00+00:00",
        })),
      ])),
    );
    const container = mount();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe("/api/reader/investigations?offset=0&limit=20");

    const rows = [...container.querySelectorAll(".investigation-group")];
    expect(rows).toHaveLength(2);
    expect(rows[0].querySelector(".investigation-group-count")!.textContent).toBe("3 reports");
    expect(rows[0].querySelector(".investigation-group-headline")!.textContent).toBe(
      "Resolver keeps failing",
    );
    expect(rows[0].querySelector(".investigation-group-meta")!.textContent).toBe(
      "medium confidence · 2026-11-27 08:05 UTC",
    );
    expect(rows[1].querySelector(".investigation-group-count")!.textContent).toBe("1 report");
    expect(rows[1].querySelector(".investigation-group-meta")!.textContent).toBe(
      "low confidence · 2026-11-26 23:00 UTC",
    );
    expect(rows[0].querySelector(".investigation-group-body")).toBeNull();
  });

  it("loads more groups from the sentinel, deduping repeated group ids", async () => {
    installObserver();
    const fetch = stubFetch(
      jsonResponse(listResponse(3, [
        groupSummary("g-1", 2, summary("r-2")),
        groupSummary("g-2", 1, summary("r-1")),
      ])),
      jsonResponse(listResponse(3, [
        groupSummary("g-2", 1, summary("r-1")),
        groupSummary("g-3", 4, summary("r-0")),
      ])),
    );
    const container = mount();
    await settle();
    expect(container.querySelectorAll(".investigation-group")).toHaveLength(2);

    latestObserver().fire(true);
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][0]).toBe("/api/reader/investigations?offset=2&limit=20");
    const rows = [...container.querySelectorAll(".investigation-group")];
    expect(rows).toHaveLength(3);
    expect(rows.map((row) => row.querySelector(".investigation-group-count")!.textContent))
      .toEqual(["2 reports", "1 report", "4 reports"]);
    expect(container.querySelector(".feed-sentinel")).toBeNull();

    latestObserver().fire(true);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("shows an empty state when no investigations exist", async () => {
    installObserver();
    stubFetch(jsonResponse(listResponse(0, [])));
    const container = mount();
    await settle();

    expect(container.querySelector(".investigations-empty")!.textContent).toBe(
      "No investigations have been filed yet.",
    );
    expect(container.querySelector(".feed-sentinel")).toBeNull();
  });

  it("expands a group, fetches its reports, renders every analysis section, and loads more", async () => {
    installObserver();
    const first = report("r-2", {
      headline: "DNS resolver fails",
      status: "complete",
      confidence: "high",
      finding: "CoreDNS restarted repeatedly",
      impact: "LAN name resolution dropped",
      triage_reason: "Repeated resolver errors",
      evidence: ["dnsmasq: failed to bind", "coredns: crashloop"],
      alternatives: ["Restart resolver", "Replace SD card"],
      next_checks: ["Read dmesg", "Check SD health"],
      limitations: "Single-node evidence only",
    });
    const second = report("r-1", { headline: "DNS resolver fails again" });
    const third = report("r-0", { headline: "DNS resolver recurrence" });
    const fetch = stubFetch(
      jsonResponse(listResponse(1, [groupSummary("g-1", 3, first)])),
      jsonResponse(groupResponse("g-1", 3, [first, second], true)),
      jsonResponse(groupResponse("g-1", 3, [second, third], false)),
    );
    const container = mount();
    await settle();

    (container.querySelector(".investigation-group-summary") as HTMLButtonElement).click();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][0]).toBe(
      "/api/reader/investigations/group/g-1?offset=0&limit=50",
    );

    const reports = [...container.querySelectorAll(".investigation-report")];
    expect(reports).toHaveLength(2);
    expect(reports[0].querySelector(".investigation-report-headline")!.textContent).toBe(
      "DNS resolver fails",
    );
    expect(reports[0].querySelector(".investigation-report-meta")!.textContent).toBe(
      "complete · high confidence · 2026-11-27 12:34 UTC",
    );

    const sections = [...reports[0].querySelectorAll(".investigation-report-section")];
    expect(sections.map((section) =>
      section.querySelector(".investigation-report-label")!.textContent)).toEqual([
      "Finding",
      "Impact",
      "Triage reason",
      "Evidence",
      "Alternatives",
      "Next checks",
      "Limitations",
    ]);
    expect(sections[0].querySelector(".investigation-report-text")!.textContent).toBe(
      "CoreDNS restarted repeatedly",
    );
    expect(sections[3].querySelectorAll(".investigation-report-item").length).toBe(2);
    expect(sections[3].querySelector(".investigation-report-item")!.textContent).toBe(
      "dnsmasq: failed to bind",
    );
    expect(sections[4].querySelectorAll(".investigation-report-item").length).toBe(2);
    expect(sections[5].querySelectorAll(".investigation-report-item").length).toBe(2);
    expect(sections[6].querySelector(".investigation-report-text")!.textContent).toBe(
      "Single-node evidence only",
    );
    expect(reports[0].querySelector(".investigation-report-link")!.getAttribute("href")).toBe(
      "/investigations/r-2",
    );
    // Group payloads omit the prompt; the list view loads it on demand.
    const handoff = reports[0].querySelector(".investigation-handoff")!;
    const prompt = handoff.querySelector(".investigation-handoff-prompt") as HTMLElement;
    expect(prompt.hidden).toBe(true);
    expect(prompt.textContent).toBe("");

    latestObserver().fire(true);
    await settle();

    expect(fetch).toHaveBeenCalledTimes(3);
    expect(fetch.mock.calls[2][0]).toBe(
      "/api/reader/investigations/group/g-1?offset=2&limit=50",
    );
    expect([...container.querySelectorAll(".investigation-report-headline")]
      .map((node) => node.textContent)).toEqual([
      "DNS resolver fails",
      "DNS resolver fails again",
      "DNS resolver recurrence",
    ]);
    expect(container.querySelector(".feed-sentinel")).toBeNull();
  });

  it("keeps an expanded group loaded when it is collapsed and reopened", async () => {
    installObserver();
    const fetch = stubFetch(
      jsonResponse(listResponse(1, [groupSummary("g-1", 1, summary("r-1"))])),
      jsonResponse(groupResponse("g-1", 1, [summary("r-1")], false)),
    );
    const container = mount();
    await settle();

    const toggle = container.querySelector(".investigation-group-summary") as HTMLButtonElement;
    toggle.click();
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);

    toggle.click();
    await settle();
    expect(container.querySelector(".investigation-report")).toBeNull();
    expect(toggle.getAttribute("aria-expanded")).toBe("false");

    toggle.click();
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(container.querySelectorAll(".investigation-report")).toHaveLength(1);
  });

  it("advances the server offset past an all-duplicate group page", async () => {
    installObserver();
    const g1 = groupSummary("g-1", 2, summary("r-2"));
    const g2 = groupSummary("g-2", 1, summary("r-1"));
    const fetch = stubFetch(
      jsonResponse(listResponse(4, [g1, g2])),
      jsonResponse(listResponse(4, [g1, g2])),
    );
    const container = mount();
    await settle();

    latestObserver().fire(true);
    await settle();

    expect(fetch.mock.calls[1][0]).toBe("/api/reader/investigations?offset=2&limit=20");
    expect(container.querySelectorAll(".investigation-group")).toHaveLength(2);
    expect(container.querySelector(".feed-sentinel")).toBeNull();

    latestObserver().fire(true);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("advances group paging past an all-duplicate report page", async () => {
    installObserver();
    const a = report("r-2");
    const b = report("r-1");
    const c = report("r-0");
    const fetch = stubFetch(
      jsonResponse(listResponse(1, [groupSummary("g-1", 3, a)])),
      jsonResponse(groupResponse("g-1", 3, [a, b], true)),
      jsonResponse(groupResponse("g-1", 3, [a, b], true)),
      jsonResponse(groupResponse("g-1", 3, [c], false)),
    );
    const container = mount();
    await settle();

    (container.querySelector(".investigation-group-summary") as HTMLButtonElement).click();
    await settle();
    expect(container.querySelectorAll(".investigation-report")).toHaveLength(2);

    latestObserver().fire(true);
    await settle();
    expect(container.querySelectorAll(".investigation-report")).toHaveLength(2);

    latestObserver().fire(true);
    await settle();

    expect(fetch.mock.calls[3][0]).toBe(
      "/api/reader/investigations/group/g-1?offset=4&limit=50",
    );
    expect([...container.querySelectorAll(".investigation-report-headline")]
      .map((node) => node.textContent)).toEqual([
      "Incident r-2",
      "Incident r-1",
      "Incident r-0",
    ]);
    expect(container.querySelector(".feed-sentinel")).toBeNull();
  });

  it("loads a group report's handoff prompt on demand", async () => {
    installObserver();
    const row = report("r-2");
    const fetch = stubFetch(
      jsonResponse(listResponse(1, [groupSummary("g-1", 1, row)])),
      jsonResponse(groupResponse("g-1", 1, [row], false)),
      jsonResponse({ report: { ...row, handoff_prompt: "Fetched handoff prompt." } }),
    );
    const container = mount();
    await settle();

    (container.querySelector(".investigation-group-summary") as HTMLButtonElement).click();
    await settle();

    const handoff = container.querySelector(".investigation-handoff")!;
    const prompt = handoff.querySelector(".investigation-handoff-prompt") as HTMLElement;
    (handoff.querySelector(".investigation-handoff-toggle") as HTMLButtonElement).click();
    await settle();

    expect(fetch).toHaveBeenCalledTimes(3);
    expect(fetch.mock.calls[2][0]).toBe("/api/reader/investigations/r-2");
    expect(prompt.hidden).toBe(false);
    expect(prompt.textContent).toBe("Fetched handoff prompt.");
  });

  it("copies a group report's prompt after loading it on demand", async () => {
    installObserver();
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const row = report("r-2");
    stubFetch(
      jsonResponse(listResponse(1, [groupSummary("g-1", 1, row)])),
      jsonResponse(groupResponse("g-1", 1, [row], false)),
      jsonResponse({ report: { ...row, handoff_prompt: "Fetched handoff prompt." } }),
    );
    const container = mount();
    await settle();

    (container.querySelector(".investigation-group-summary") as HTMLButtonElement).click();
    await settle();

    const handoff = container.querySelector(".investigation-handoff")!;
    (handoff.querySelector(".investigation-handoff-copy") as HTMLButtonElement).click();
    await settle();

    expect(writeText).toHaveBeenCalledWith("Fetched handoff prompt.");
    expect(handoff.querySelector(".investigation-handoff-status")!.textContent).toBe("Copied");
  });

  it("requests a group's first page once when reopened before it settles", async () => {
    installObserver();
    const fetch = stubFetch(
      jsonResponse(listResponse(1, [groupSummary("g-1", 1, summary("r-1"))])),
      jsonResponse(groupResponse("g-1", 1, [summary("r-1")], false)),
    );
    const container = mount();
    await settle();

    const toggle = container.querySelector(".investigation-group-summary") as HTMLButtonElement;
    toggle.click();
    toggle.click();
    toggle.click();
    await settle();

    const groupCalls = fetch.mock.calls
      .map((call) => String(call[0]))
      .filter((url) => url.includes("/investigations/group/"));
    expect(groupCalls).toEqual(["/api/reader/investigations/group/g-1?offset=0&limit=50"]);
    expect(container.querySelectorAll(".investigation-report")).toHaveLength(1);
  });
});
