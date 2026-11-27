import { createRoot, flush } from "solid-js";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  createLiveResource,
  type LiveResource,
  type LiveResourceOptions,
} from "./live";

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

function mount(
  fetcher: (signal?: AbortSignal) => Promise<Value>,
  options: LiveResourceOptions<Value> = { intervalMs: 60_000 },
) {
  let resource!: LiveResource<Value>;
  let dispose!: () => void;
  createRoot((rootDispose) => {
    dispose = rootDispose;
    resource = createLiveResource(fetcher, options);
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

  it("keeps polling at the fixed cadence after an initial failure", async () => {
    vi.useFakeTimers();
    const fetcher = stubFetcher(new Error("boom"), { value: 3 });
    const { resource, dispose } = mount(fetcher);
    await vi.advanceTimersByTimeAsync(0);
    expect(resource.error()).toBe("boom");

    await vi.advanceTimersByTimeAsync(60_000);

    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(resource.data()).toEqual({ value: 3 });
    expect(resource.error()).toBeNull();
    dispose();
    vi.useRealTimers();
  });

  it("uses the fallback cadence until a payload-derived interval arrives", async () => {
    vi.useFakeTimers();
    const fetcher = stubFetcher(new Error("boom"), { value: 3 }, { value: 4 });
    const { resource, dispose } = mount(fetcher, {
      interval: () => 5_000,
      fallbackIntervalMs: 60_000,
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(fetcher).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(59_999);
    expect(fetcher).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(resource.data()).toEqual({ value: 3 });

    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(resource.data()).toEqual({ value: 4 });
    dispose();
    vi.useRealTimers();
  });

  it("retains the payload cadence after a failed poll despite a fallback", async () => {
    vi.useFakeTimers();
    const fetcher = stubFetcher({ value: 1 }, new Error("poll failed"), { value: 2 });
    const { resource, dispose } = mount(fetcher, {
      interval: () => 5_000,
      fallbackIntervalMs: 60_000,
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(fetcher).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(resource.data()).toEqual({ value: 1 });

    // The failed poll must reschedule at the established 5 s, not the fallback.
    await vi.advanceTimersByTimeAsync(4_999);
    expect(fetcher).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(1);
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(resource.data()).toEqual({ value: 2 });
    dispose();
    vi.useRealTimers();
  });

  it("keeps polling at the payload cadence after a failure with no fallback", async () => {
    vi.useFakeTimers();
    const fetcher = stubFetcher({ value: 1 }, new Error("poll failed"), { value: 2 });
    const { resource, dispose } = mount(fetcher, { interval: () => 5_000 });
    await vi.advanceTimersByTimeAsync(0);

    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetcher).toHaveBeenCalledTimes(2);

    // A payload-only caller must not stop polling after one failure.
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(resource.data()).toEqual({ value: 2 });
    dispose();
    vi.useRealTimers();
  });
});
