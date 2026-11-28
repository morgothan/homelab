import { flush } from "solid-js";
import { describe, expect, it } from "vitest";
import type { Edition, FeedResponse } from "./api";
import { createFeedStore, type FeedFetcher } from "./feed";

function edition(date: string, built_at: string | null = `${date}T06:00:00+00:00`): Edition {
  return {
    date,
    built_at,
    generation_status: "ok",
    lead: { headline: `${date} lead`, blurb: "Lead blurb.", section: "City Hall" },
    sections: [],
    investigations: [],
  };
}

interface Call {
  before: string | null;
  limit: number;
}

/** Await PROMISE, then commit Solid 2's queued signal writes. */
async function settled(promise: Promise<unknown>): Promise<void> {
  await promise;
  flush();
}

/** Fake fetcher that records calls and replays queued pages. */
function fake(pages: Array<FeedResponse | Error>) {
  const calls: Call[] = [];
  const fetcher: FeedFetcher = async (before, limit) => {
    calls.push({ before, limit });
    const next = pages.shift();
    if (!next) throw new Error("no more pages queued");
    if (next instanceof Error) throw next;
    return next;
  };
  return { calls, fetcher };
}

describe("createFeedStore", () => {
  it("fetches the first page from the newest end", async () => {
    const calls: Call[] = [];
    const gate = Promise.withResolvers<FeedResponse>();
    const fetcher: FeedFetcher = (before, limit) => {
      calls.push({ before, limit });
      return gate.promise;
    };
    const store = createFeedStore(fetcher);
    expect(store.editions()).toEqual([]);
    expect(store.loading()).toBe(false);

    const pending = store.loadMore();
    flush();
    expect(store.loading()).toBe(true);

    gate.resolve({ editions: [edition("2026-11-27"), edition("2026-11-26")], next_before: "2026-11-25" });
    await settled(pending);

    expect(calls).toEqual([{ before: null, limit: 8 }]);
    expect(store.editions().map((e) => e.date)).toEqual(["2026-11-27", "2026-11-26"]);
    expect(store.loading()).toBe(false);
    expect(store.exhausted()).toBe(false);
    expect(store.error()).toBeNull();
  });

  it("appends later pages using the returned cursor", async () => {
    const { calls, fetcher } = fake([
      { editions: [edition("2026-11-27")], next_before: "2026-11-26" },
      { editions: [edition("2026-11-26"), edition("2026-11-25")], next_before: "2026-11-24" },
      { editions: [edition("2026-11-24")], next_before: null },
    ]);
    const store = createFeedStore(fetcher);

    await settled(store.loadMore());
    await settled(store.loadMore());
    expect(store.editions().map((e) => e.date)).toEqual([
      "2026-11-27", "2026-11-26", "2026-11-25",
    ]);

    await settled(store.loadMore());
    expect(calls.map((call) => call.before)).toEqual([null, "2026-11-26", "2026-11-24"]);
    expect(store.editions().map((e) => e.date)).toEqual([
      "2026-11-27", "2026-11-26", "2026-11-25", "2026-11-24",
    ]);
  });

  it("dedupes overlapping dates without reordering", async () => {
    const { fetcher } = fake([
      { editions: [edition("2026-11-27"), edition("2026-11-26")], next_before: "2026-11-25" },
      { editions: [edition("2026-11-26"), edition("2026-11-25")], next_before: "2026-11-24" },
    ]);
    const store = createFeedStore(fetcher);

    await settled(store.loadMore());
    await settled(store.loadMore());
    expect(store.editions().map((e) => e.date)).toEqual(["2026-11-27", "2026-11-26", "2026-11-25"]);
  });

  it("stops at the end of the archive", async () => {
    const { calls, fetcher } = fake([
      { editions: [edition("2026-11-27")], next_before: null },
    ]);
    const store = createFeedStore(fetcher);

    await settled(store.loadMore());
    expect(store.exhausted()).toBe(true);

    await settled(store.loadMore());
    expect(calls).toHaveLength(1);
    expect(store.loading()).toBe(false);
  });

  it("keeps accumulated editions when a page fails", async () => {
    const { calls, fetcher } = fake([
      { editions: [edition("2026-11-27")], next_before: "2026-11-26" },
      new Error("network down"),
      { editions: [edition("2026-11-26")], next_before: null },
    ]);
    const store = createFeedStore(fetcher);

    await settled(store.loadMore());
    await settled(store.loadMore());

    expect(store.editions().map((e) => e.date)).toEqual(["2026-11-27"]);
    expect(store.error()).toMatch(/network down/);
    expect(store.loading()).toBe(false);
    expect(store.exhausted()).toBe(false);

    // Retry uses the same cursor and clears the error on success.
    await settled(store.loadMore());
    expect(calls.map((call) => call.before)).toEqual([null, "2026-11-26", "2026-11-26"]);
    expect(store.error()).toBeNull();
    expect(store.editions().map((e) => e.date)).toEqual(["2026-11-27", "2026-11-26"]);
  });

  it("guards against concurrent loadMore calls", async () => {
    const { calls, fetcher } = fake([
      { editions: [edition("2026-11-27")], next_before: "2026-11-26" },
    ]);
    const store = createFeedStore(fetcher);

    await settled(Promise.all([store.loadMore(), store.loadMore()]));
    expect(calls).toHaveLength(1);
    expect(store.loading()).toBe(false);
  });

  it("replaces the first edition only when built_at changes", async () => {
    const { calls, fetcher } = fake([
      { editions: [edition("2026-11-27", "2026-11-27T06:00:00+00:00"), edition("2026-11-26")], next_before: "2026-11-25" },
      { editions: [edition("2026-11-27", "2026-11-27T06:00:00+00:00")], next_before: null },
      { editions: [edition("2026-11-27", "2026-11-27T12:00:00+00:00")], next_before: null },
      { editions: [edition("2026-11-25")], next_before: null },
    ]);
    const store = createFeedStore(fetcher);
    await settled(store.loadMore());

    // Same built_at: no-op, no reordering, no cursor reset.
    await settled(store.refreshLive());
    expect(store.editions().map((e) => e.built_at)).toEqual([
      "2026-11-27T06:00:00+00:00", "2026-11-26T06:00:00+00:00",
    ]);

    // Changed built_at: only that edition is replaced.
    await settled(store.refreshLive());
    expect(store.editions().map((e) => e.date)).toEqual(["2026-11-27", "2026-11-26"]);
    expect(store.editions()[0].built_at).toBe("2026-11-27T12:00:00+00:00");
    expect(store.editions()[1].built_at).toBe("2026-11-26T06:00:00+00:00");
    expect(store.exhausted()).toBe(false);

    // The cursor still points at the next page.
    await settled(store.loadMore());
    expect(calls.at(-1)).toEqual({ before: "2026-11-25", limit: 8 });
    expect(store.editions().map((e) => e.date)).toEqual([
      "2026-11-27", "2026-11-26", "2026-11-25",
    ]);
  });

  it("does nothing for a live edition whose date is not accumulated", async () => {
    const { fetcher } = fake([
      { editions: [edition("2026-11-27")], next_before: "2026-11-26" },
      { editions: [edition("2026-11-28")], next_before: null },
    ]);
    const store = createFeedStore(fetcher);
    await settled(store.loadMore());

    await settled(store.refreshLive());
    expect(store.editions().map((e) => e.date)).toEqual(["2026-11-27"]);
    expect(store.exhausted()).toBe(false);
  });

  it("keeps the exhausted state and cursor through live refresh", async () => {
    const { fetcher } = fake([
      { editions: [edition("2026-11-27")], next_before: null },
      { editions: [edition("2026-11-27", "2026-11-27T09:00:00+00:00")], next_before: null },
    ]);
    const store = createFeedStore(fetcher);
    await settled(store.loadMore());
    expect(store.exhausted()).toBe(true);

    await settled(store.refreshLive());
    expect(store.exhausted()).toBe(true);
    expect(store.editions()[0].built_at).toBe("2026-11-27T09:00:00+00:00");
  });

  it("keeps only one live poll in flight", async () => {
    const calls: Call[] = [];
    const firstGate = Promise.withResolvers<FeedResponse>();
    const secondGate = Promise.withResolvers<FeedResponse>();
    let refreshCount = 0;
    const fetcher: FeedFetcher = (before, limit) => {
      calls.push({ before, limit });
      if (calls.length === 1) {
        return Promise.resolve({
          editions: [edition("2026-11-27", "2026-11-27T06:00:00+00:00")],
          next_before: "2026-11-26",
        });
      }
      return refreshCount++ === 0 ? firstGate.promise : secondGate.promise;
    };
    const store = createFeedStore(fetcher);
    await settled(store.loadMore());

    // A second poll while the first is in flight is skipped, not queued.
    const first = store.refreshLive();
    const overlapping = store.refreshLive();
    expect(calls).toHaveLength(2);
    firstGate.resolve({ editions: [edition("2026-11-27", "2026-11-27T12:00:00+00:00")], next_before: null });
    await settled(Promise.all([first, overlapping]));
    expect(store.editions()[0].built_at).toBe("2026-11-27T12:00:00+00:00");

    // The guard clears once the poll settles.
    const third = store.refreshLive();
    expect(calls).toHaveLength(3);
    secondGate.resolve({ editions: [edition("2026-11-27", "2026-11-27T18:00:00+00:00")], next_before: null });
    await settled(third);
    expect(store.editions()[0].built_at).toBe("2026-11-27T18:00:00+00:00");
  });

  it("ignores live refresh failures", async () => {
    const { fetcher } = fake([
      { editions: [edition("2026-11-27")], next_before: "2026-11-26" },
      new Error("poll failed"),
    ]);
    const store = createFeedStore(fetcher);
    await settled(store.loadMore());

    await settled(store.refreshLive());
    expect(store.error()).toBeNull();
    expect(store.editions().map((e) => e.date)).toEqual(["2026-11-27"]);
  });
});
