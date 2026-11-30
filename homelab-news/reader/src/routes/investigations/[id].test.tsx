import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { InvestigationDetail } from "./[id]";
import type { InvestigationReport } from "../../api";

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
    json: async () => ({ detail: "investigation not found" }),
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

function mount(id: string) {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <InvestigationDetail id={id} />, container);
  return container;
}

const REPORT: InvestigationReport = {
  id: "r-1",
  headline: "DNS resolver fails",
  investigated_at: "2026-11-27T12:34:56+00:00",
  confidence: "medium",
  status: "complete",
  finding: "CoreDNS restarted repeatedly",
  impact: "LAN name resolution dropped",
  triage_reason: "Repeated resolver errors",
  evidence: ["dnsmasq: failed to bind", "coredns: crashloop"],
  alternatives: ["Restart resolver", "Replace SD card"],
  next_checks: ["Read dmesg", "Check SD health"],
  limitations: "Single-node evidence only",
  handoff_prompt: "Detailed handoff prompt for the DNS resolver incident.",
};

describe("InvestigationDetail", () => {
  it("fetches one report by id and renders every analysis section", async () => {
    const fetch = stubFetch(jsonResponse({ report: REPORT }));
    const container = mount("r-1");
    await settle();

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe("/api/reader/investigations/r-1");

    expect(container.querySelector(".investigation-report-headline")!.textContent).toBe(
      "DNS resolver fails",
    );
    expect(container.querySelector(".investigation-report-meta")!.textContent).toBe(
      "complete · medium confidence · 2026-11-27 12:34 UTC",
    );
    const sections = [...container.querySelectorAll(".investigation-report-section")];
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
    expect(sections[2].querySelector(".investigation-report-text")!.textContent).toBe(
      "Repeated resolver errors",
    );
    expect(sections[5].querySelectorAll(".investigation-report-item").length).toBe(2);
    expect(container.querySelector(".investigation-missing")).toBeNull();
    expect(container.querySelector(".investigation-detail-error")).toBeNull();
    expect(container.querySelector(".investigation-detail-back")!.getAttribute("href")).toBe(
      "/investigations",
    );

    const handoff = container.querySelector(".investigation-handoff");
    expect(handoff).not.toBeNull();
    expect(handoff!.querySelector(".investigation-handoff-title")!.textContent).toBe(
      "For a more detailed analysis/fix",
    );
    const prompt = handoff!.querySelector(".investigation-handoff-prompt") as HTMLElement;
    expect(prompt.textContent).toBe(REPORT.handoff_prompt);
    expect(prompt.hidden).toBe(false);
    expect(handoff!.querySelector(".investigation-handoff-copy")!.textContent).toBe("Copy prompt");
  });

  it("copies the handoff prompt to the clipboard", async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    stubFetch(jsonResponse({ report: REPORT }));
    const container = mount("r-1");
    await settle();

    (container.querySelector(".investigation-handoff-copy") as HTMLButtonElement).click();
    await settle();

    expect(writeText).toHaveBeenCalledWith(REPORT.handoff_prompt);
    expect(container.querySelector(".investigation-handoff-status")!.textContent).toBe("Copied");
  });

  it("shows a not-found state for an unknown report id", async () => {
    stubFetch(errorResponse(404, "Not Found"));
    const container = mount("missing");
    await settle();

    const missing = container.querySelector(".investigation-missing");
    expect(missing).not.toBeNull();
    expect(missing!.textContent).toContain("Investigation not found.");
    expect(missing!.textContent).toContain("missing");
    expect(container.querySelector(".investigation-report")).toBeNull();
    expect(container.querySelector(".investigation-detail-error")).toBeNull();
  });
});
