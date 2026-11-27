/** Accumulates feed pages and keeps the newest edition live. */

import { createSignal, type Accessor } from "solid-js";
import { fetchFeed, type Edition, type FeedResponse } from "./api";

export interface FeedFetcher {
  (before: string | null, limit: number, signal?: AbortSignal): Promise<FeedResponse>;
}

export interface FeedStore {
  editions: Accessor<Edition[]>;
  loading: Accessor<boolean>;
  error: Accessor<string | null>;
  exhausted: Accessor<boolean>;
  loadMore(): Promise<void>;
  refreshLive(): Promise<void>;
}

/** Append INCOMING editions whose date is not already accumulated, in page order. */
function appendUnique(previous: Edition[], incoming: Edition[]): Edition[] {
  const seen = new Set(previous.map((edition) => edition.date));
  const appended = previous.slice();
  for (const edition of incoming) {
    if (!edition.date || seen.has(edition.date)) continue;
    seen.add(edition.date);
    appended.push(edition);
  }
  return appended.length === previous.length ? previous : appended;
}

function message(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function createFeedStore(fetcher: FeedFetcher = fetchFeed, pageSize = 8): FeedStore {
  const [editions, setEditions] = createSignal<Edition[]>([]);
  const [loading, setLoading] = createSignal(false);
  const [error, setError] = createSignal<string | null>(null);
  const [exhausted, setExhausted] = createSignal(false);
  // Cursor for the next page; null means "from the newest edition".
  let before: string | null = null;
  // Plain flag, not the signal: writes commit on flush, so a second caller in
  // the same tick could still observe `loading()` false.
  let inFlight = false;
  // Only one live poll at a time; a slower older poll must not overwrite one
  // already applied.
  let refreshing = false;

  async function loadMore(): Promise<void> {
    if (inFlight || exhausted()) return;
    inFlight = true;
    setLoading(true);
    setError(null);
    const cursor = before;
    try {
      const page = await fetcher(cursor, pageSize);
      setEditions((previous) => appendUnique(previous, page.editions));
      before = page.next_before;
      if (page.next_before === null) setExhausted(true);
    } catch (failure) {
      // Keep everything already accumulated; retry resumes from the same cursor.
      setError(message(failure));
    } finally {
      inFlight = false;
      setLoading(false);
    }
  }

  async function refreshLive(): Promise<void> {
    if (refreshing) return;
    refreshing = true;
    let page: FeedResponse;
    try {
      page = await fetcher(null, 1);
    } catch {
      // A background poll must never disturb the reading view.
      return;
    } finally {
      refreshing = false;
    }
    const latest = page.editions[0];
    if (!latest) return;
    setEditions((previous) => {
      const index = previous.findIndex((edition) => edition.date === latest.date);
      if (index === -1) return previous;
      if (previous[index].built_at === latest.built_at) return previous;
      const next = previous.slice();
      next[index] = latest;
      return next;
    });
  }

  return { editions, loading, error, exhausted, loadMore, refreshLive };
}
