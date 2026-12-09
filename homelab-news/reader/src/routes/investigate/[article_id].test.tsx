import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { InvestigatePage } from "./[article_id]";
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

function refusalResponse(status: number, payload: unknown): Response {
  return {
    ok: false,
    status,
    statusText: "Refused",
    json: async () => payload,
  } as unknown as Response;
}

function mount(articleId: string, date: string) {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <InvestigatePage articleId={articleId} date={date} />, container);
  return container;
}

const ARTICLE_ID = "0123456789abcdef0123";
const DATE = "2026-11-27";
const STORY = {
  headline: "DNS resolver fails",
  blurb: "LAN name resolution dropped for an hour.",
  section: "Homelab",
};
const REPORT: InvestigationReport = {
  id: "r-1",
  headline: "DNS resolver fails",
  investigated_at: "2026-11-27T12:34:56+00:00",
  confidence: "medium",
  status: "complete",
  finding: "CoreDNS restarted repeatedly",
  impact: "LAN name resolution dropped",
  triage_reason: "Repeated resolver errors",
  evidence: ["coredns: crashloop"],
  alternatives: ["Restart resolver"],
  next_checks: ["Read dmesg"],
  limitations: "Single-node evidence only",
  handoff_prompt: "Detailed handoff prompt for the resolver incident.",
};

describe("InvestigatePage", () => {
  it("explains a missing story id or date without starting anything", async () => {
    const fetch = vi.fn(async () => jsonResponse({}));
    vi.stubGlobal("fetch", fetch);
    const container = mount("", "");
    await settle();

    expect(fetch).not.toHaveBeenCalled();
    const missing = container.querySelector(".investigate-missing-date");
    expect(missing).not.toBeNull();
    expect(missing!.textContent).toContain("Story not specified.");
    const links = [...missing!.querySelectorAll("a")].map((link) => link.getAttribute("href"));
    expect(links).toEqual(["/archive", "/investigations"]);
    expect(container.querySelector(".investigate-loading")).toBeNull();
  });

  it("starts one investigation, shows the story, and polls to its report", async () => {
    let polls = 0;
    const fetch = vi.fn(async (input: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        return jsonResponse({ status: "running", story: STORY });
      }
      polls += 1;
      return jsonResponse({ status: "complete", report: REPORT });
    });
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();

    expect(fetch.mock.calls[0][0]).toBe("/api/reader/investigations/start");
    expect(fetch.mock.calls[0][1]!.body).toBe(
      JSON.stringify({ article_id: ARTICLE_ID, date: DATE }),
    );
    expect(container.querySelector(".page-title")!.textContent).toBe(STORY.headline);
    expect(container.querySelector(".page-deck")!.textContent).toBe(STORY.blurb);
    expect(container.querySelector(".investigate-status")!.textContent).toBe(
      "The Investigation Desk is reading the evidence…",
    );
    expect(container.querySelector(".investigation-report")).toBeNull();

    await vi.advanceTimersByTimeAsync(2000);
    await settle();

    expect(fetch.mock.calls[1][0]).toBe(
      `/api/reader/investigations/status/${ARTICLE_ID}?date=${DATE}`,
    );
    expect(container.querySelector(".investigate-status")).toBeNull();
    expect(container.querySelector(".investigation-report-headline")!.textContent).toBe(
      REPORT.headline,
    );
    expect(container.querySelector(".investigation-report-link")!.getAttribute("href")).toBe(
      "/investigations/r-1",
    );
    expect(container.querySelector(".investigate-back")!.getAttribute("href")).toBe(
      "/investigations",
    );
    const editionLinks = [...container.querySelectorAll(".investigate-back")];
    expect(editionLinks[1].getAttribute("href")).toBe(`/archive/${DATE}`);

    const handoff = container.querySelector(".investigation-handoff")!;
    expect(handoff.querySelector(".investigation-handoff-prompt")!.textContent).toBe(
      REPORT.handoff_prompt,
    );
    expect(handoff.querySelector(".investigation-handoff-copy")!.textContent).toBe("Copy prompt");
  });

  it("shows the story image between the deck and the investigation details", async () => {
    const story = {
      ...STORY,
      image: "/images/charts/2026-11-27-blocked-requests.svg",
      image_alt: "Blocked requests (403) per hour",
    };
    const fetch = vi.fn(async (_input: string, init?: RequestInit) =>
      init?.method === "POST"
        ? jsonResponse({ status: "running", story })
        : jsonResponse({ status: "complete", report: REPORT }),
    );
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();

    const figure = container.querySelector(".investigate-figure");
    expect(figure).not.toBeNull();
    const img = figure!.querySelector("img") as HTMLImageElement;
    expect(img.getAttribute("src")).toBe(story.image);
    expect(img.getAttribute("alt")).toBe(story.image_alt);
    expect(img.getAttribute("loading")).toBe("lazy");
    // The image sits after the deck and before the investigation report.
    const deck = container.querySelector(".page-deck")!;
    expect(deck.compareDocumentPosition(figure!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("renders no image figure when the story has none", async () => {
    const fetch = vi.fn(async (_input: string, init?: RequestInit) =>
      init?.method === "POST"
        ? jsonResponse({ status: "running", story: STORY })
        : jsonResponse({ status: "complete", report: REPORT }),
    );
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();

    expect(container.querySelector(".page-title")!.textContent).toBe(STORY.headline);
    expect(container.querySelector(".investigate-figure")).toBeNull();
  });

  it("polls queued work until it starts running", async () => {
    let polls = 0;
    const fetch = vi.fn(async (_input: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        return jsonResponse({ status: "queued", story: STORY });
      }
      polls += 1;
      return jsonResponse(polls === 1 ? { status: "running" } : { status: "complete", report: REPORT });
    });
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();

    expect(container.querySelector(".investigate-status")!.textContent).toBe(
      "Waiting for the newsroom…",
    );

    await vi.advanceTimersByTimeAsync(2000);
    await settle();
    expect(container.querySelector(".investigate-status")!.textContent).toBe(
      "The Investigation Desk is reading the evidence…",
    );

    await vi.advanceTimersByTimeAsync(2000);
    await settle();
    expect(container.querySelector(".investigation-report")).not.toBeNull();
    expect(fetch).toHaveBeenCalledTimes(3);
  });

  it("shows an ineligible story's reason without polling", async () => {
    const fetch = vi.fn(async () =>
      jsonResponse({ status: "ineligible", story: STORY, reason: "Too vague to investigate." }),
    );
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();
    await vi.advanceTimersByTimeAsync(4000);

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(container.querySelector(".page-title")!.textContent).toBe(STORY.headline);
    const ineligible = container.querySelector(".investigate-ineligible");
    expect(ineligible).not.toBeNull();
    expect(ineligible!.textContent).toContain("Not eligible for investigation.");
    expect(ineligible!.textContent).toContain("Too vague to investigate.");
    expect(container.querySelector(".investigate-status")).toBeNull();
    expect(container.querySelector(".investigation-report")).toBeNull();
  });

  it("explains a stale story link without offering a retry", async () => {
    const fetch = vi.fn(async () =>
      refusalResponse(404, {
        status: "stale",
        reason: "This story is no longer in the current edition. Reload the front page and try again.",
      }),
    );
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();
    await vi.advanceTimersByTimeAsync(4000);

    expect(fetch).toHaveBeenCalledTimes(1);
    const stale = container.querySelector(".investigate-stale");
    expect(stale).not.toBeNull();
    expect(stale!.textContent).toContain("Story no longer in this edition.");
    expect(stale!.textContent).toContain("Reload the front page and try again.");
    const links = [...stale!.querySelectorAll("a")].map((link) => link.getAttribute("href"));
    expect(links).toEqual(["/", "/archive"]);
    expect(container.querySelector(".investigate-retry")).toBeNull();
    expect(container.querySelector(".investigate-status")).toBeNull();
    expect(container.querySelector(".investigation-report")).toBeNull();
  });

  it("clears a previously shown story when a retry turns stale", async () => {
    let posts = 0;
    const fetch = vi.fn(async (_input: string, init?: RequestInit) => {
      if (init?.method !== "POST") throw new Error("unexpected poll");
      posts += 1;
      if (posts === 1) {
        return refusalResponse(429, {
          status: "busy",
          story: STORY,
          reason: "The Investigation Desk is busy. Try again shortly.",
        });
      }
      return refusalResponse(404, {
        status: "stale",
        reason: "This story is no longer in the current edition. Reload the front page and try again.",
      });
    });
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();

    expect(container.querySelector(".page-title")!.textContent).toBe(STORY.headline);

    (container.querySelector(".investigate-retry") as HTMLButtonElement).click();
    await settle();

    expect(posts).toBe(2);
    expect(container.querySelector(".investigate-stale")).not.toBeNull();
    expect(container.querySelector(".page-title")!.textContent).toBe(
      "Story no longer in this edition.",
    );
    expect(container.textContent).not.toContain(STORY.headline);
    expect(container.querySelector(".investigate-retry")).toBeNull();
  });

  it("offers a retry after a failed start and renders the retried report", async () => {
    let posts = 0;
    const fetch = vi.fn(async (_input: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        posts += 1;
        if (posts === 1) throw new Error("network down");
        return jsonResponse({ status: "complete", story: STORY, report: REPORT });
      }
      throw new Error("unexpected poll");
    });
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();

    const error = container.querySelector(".investigate-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("network down");
    expect(container.querySelector(".investigation-report")).toBeNull();

    (container.querySelector(".investigate-retry") as HTMLButtonElement).click();
    await settle();

    expect(posts).toBe(2);
    expect(container.querySelector(".investigate-error")).toBeNull();
    expect(container.querySelector(".investigation-report")).not.toBeNull();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("shows the busy reason and retries on demand", async () => {
    let posts = 0;
    const fetch = vi.fn(async (_input: string, init?: RequestInit) => {
      if (init?.method !== "POST") throw new Error("unexpected poll");
      posts += 1;
      if (posts === 1) {
        return refusalResponse(429, {
          status: "busy",
          story: STORY,
          reason: "The Investigation Desk is busy. Try again shortly.",
        });
      }
      return jsonResponse({ status: "complete", story: STORY, report: REPORT });
    });
    vi.stubGlobal("fetch", fetch);
    const container = mount(ARTICLE_ID, DATE);
    await settle();

    const busy = container.querySelector(".investigate-busy");
    expect(busy).not.toBeNull();
    expect(busy!.textContent).toContain("The Investigation Desk is busy. Try again shortly.");
    expect(container.querySelector(".investigation-report")).toBeNull();

    (container.querySelector(".investigate-retry") as HTMLButtonElement).click();
    await settle();

    expect(posts).toBe(2);
    expect(container.querySelector(".investigate-busy")).toBeNull();
    expect(container.querySelector(".investigation-report")).not.toBeNull();
  });

  it("stops polling when the page unmounts", async () => {
    const fetch = vi.fn(async (_input: string, init?: RequestInit) => {
      if (init?.method === "POST") return jsonResponse({ status: "running", story: STORY });
      return jsonResponse({ status: "running" });
    });
    vi.stubGlobal("fetch", fetch);
    mount(ARTICLE_ID, DATE);
    await settle();

    await vi.advanceTimersByTimeAsync(2000);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);

    dispose?.();
    dispose = undefined;
    await vi.advanceTimersByTimeAsync(4000);
    await settle();
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});
