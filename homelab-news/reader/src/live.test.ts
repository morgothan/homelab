import { createRoot, flush } from "solid-js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createLiveResource, type LiveResource } from "./live";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function settle() {
  for (let tick = 0; tick < 12; tick += 1) await Promise.resolve();
}

interface Value {
  value: number;
}

/** Fetcher yielding the queued values or throwing the queued errors. */
function stubFetcher(...responses: Array<unknown | Error>) {
  return vi.fn(async (_signal?: AbortSignal) => {
    const next = responses.shift();
    if (!next) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    return next as Value;
  });
}

function mount(fetcher: (signal?: AbortSignal) => Promise<Value>) {
  let resource!: LiveResource<Value>;
  let dispose!: () => void;
  createRoot((rootDispose) => {
    dispose = rootDispose;
    resource = createLiveResource(fetcher, { intervalMs: 60_000 });
  });
  return { resource, dispose };
}

describe("createLiveResource", () => {
  it("clears loading after a successful initial load", async () => {
    const { resource, dispose } = mount(stubFetcher({ value: 1 }));
    await settle();

    expect(resource.loading()).toBe(false);
    expect(resource.data()).toEqual({ value: 1 });
    expect(resource.error()).toBeNull();
    dispose();
  });

  it("clears loading and records the error after an initial failure", async () => {
    const { resource, dispose } = mount(stubFetcher(new Error("boom")));
    await settle();

    expect(resource.loading()).toBe(false);
    expect(resource.error()).toBe("boom");
    expect(resource.data()).toBeNull();
    dispose();
  });

  it("clears loading again after a successful retry", async () => {
    const { resource, dispose } = mount(stubFetcher(new Error("boom"), { value: 2 }));
    await settle();
    expect(resource.error()).toBe("boom");

    const retry = resource.refresh();
    flush();
    expect(resource.loading()).toBe(true);
    await retry;

    expect(resource.loading()).toBe(false);
    expect(resource.error()).toBeNull();
    expect(resource.data()).toEqual({ value: 2 });
    dispose();
  });

  it("keeps data visible when a background poll fails", async () => {
    vi.useFakeTimers();
    const { resource, dispose } = mount(stubFetcher({ value: 1 }, new Error("poll failed")));
    await vi.advanceTimersByTimeAsync(0);
    expect(resource.data()).toEqual({ value: 1 });

    await vi.advanceTimersByTimeAsync(60_000);

    expect(resource.loading()).toBe(false);
    expect(resource.data()).toEqual({ value: 1 });
    expect(resource.error()).toBeNull();
    dispose();
    vi.useRealTimers();
  });
});
