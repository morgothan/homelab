import { render } from "@solidjs/web";
import { afterEach, describe, expect, it, vi } from "vitest";
import FrontPage from "./index";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function stubFeed(...payloads: unknown[]) {
  const response = () => ({ ok: true, json: async () => payloads.shift() ?? { editions: [], next_before: null } });
  const fetch = vi.fn(async (_input: string | URL | Request, _init?: RequestInit) => response());
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <FrontPage />, container);
  return container;
}

async function settle() {
  for (let tick = 0; tick < 5; tick += 1) await Promise.resolve();
}

describe("FrontPage", () => {
  it("shows a readable empty state when there are no editions", async () => {
    stubFeed({ editions: [], next_before: null });
    const container = mount();
    await settle();

    expect(container.querySelector(".feed-empty")).not.toBeNull();
    expect(container.querySelector(".feed-empty")!.textContent).toMatch(/no editions/i);
    expect(container.querySelector(".feed-error")).toBeNull();
  });

  it("shows an error state and keeps the page usable", async () => {
    const fetch = vi.fn(async () => {
      throw new Error("reader feed unavailable");
    });
    vi.stubGlobal("fetch", fetch);
    const container = mount();
    await settle();

    const error = container.querySelector(".feed-error");
    expect(error).not.toBeNull();
    expect(error!.textContent).toContain("reader feed unavailable");
    expect(container.querySelector(".feed-empty")).toBeNull();
  });

  it("polls the live edition every 60 seconds", async () => {
    vi.useFakeTimers();
    const fetch = stubFeed(
      { editions: [], next_before: null },
      { editions: [], next_before: null },
    );
    mount();
    await vi.advanceTimersByTimeAsync(0);
    expect(fetch).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(60_000);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][0]).toMatch(/limit=1/);
  });
});
