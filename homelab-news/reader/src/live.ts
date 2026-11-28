/**
 * Repeatedly fetched page data (Current Events, Wire, Entertainment).
 *
 * The first load owns the loading/error states; later background polls only
 * replace the data, so a failed poll never disturbs the visible page.
 */

import { createSignal, onCleanup, untrack, type Accessor } from "solid-js";
import { errorMessage } from "./api";

export interface LiveResourceOptions<T> {
  /** Fixed cadence in milliseconds, scheduled immediately and after failures. */
  intervalMs?: number;
  /** Cadence read from each successful payload, in milliseconds. */
  interval?: (value: T) => number;
  /** Cadence for a failure before the payload-derived interval is known. */
  fallbackIntervalMs?: number;
}

export interface LiveResource<T> {
  data: Accessor<T | null>;
  loading: Accessor<boolean>;
  error: Accessor<string | null>;
  /** Manual retry; shows the loading state and clears the previous error. */
  refresh(): Promise<void>;
}

/**
 * Start one request immediately, then poll on a fixed or payload-derived
 * cadence. Polls never overlap a request already in flight. Cleanup aborts the
 * in-flight request and stops the timer.
 */
export function createLiveResource<T>(
  fetcher: (signal?: AbortSignal) => Promise<T>,
  options: LiveResourceOptions<T>,
): LiveResource<T> {
  const [data, setData] = createSignal<T | null>(null);
  const [loading, setLoading] = createSignal(true);
  const [error, setError] = createSignal<string | null>(null);
  let inFlight = false;
  let timer: NodeJS.Timeout | undefined;
  let controller: AbortController | undefined;
  // Last successful cadence, so a failed poll keeps the established rhythm.
  let knownInterval: number | undefined;

  function schedule(milliseconds: number): void {
    clearInterval(timer);
    timer = Number.isFinite(milliseconds) && milliseconds > 0
      ? setInterval(() => void load(false), milliseconds)
      : undefined;
  }

  async function load(showLoading: boolean): Promise<void> {
    if (inFlight) return;
    inFlight = true;
    const current = new AbortController();
    controller = current;
    // Retries show the loading state; the initial load already starts from
    // loading=true/error=null, so it writes nothing in the component's scope.
    if (showLoading) {
      setLoading(true);
      setError(null);
    }
    try {
      const value = await fetcher(current.signal);
      if (current.signal.aborted) return;
      setData(() => value);
      setError(null);
      const milliseconds = options.intervalMs ?? options.interval?.(value) ?? 0;
      knownInterval = milliseconds;
      schedule(milliseconds);
    } catch (failure) {
      if (current.signal.aborted) return;
      // Keep polling after a failure at the cadence already established: fixed,
      // from the last successful payload, or the pre-payload fallback.
      schedule(options.intervalMs ?? knownInterval ?? options.fallbackIntervalMs ?? 0);
      // A background poll must never disturb the reading view.
      if (!showLoading && untrack(() => data() !== null)) return;
      setError(errorMessage(failure));
    } finally {
      inFlight = false;
      setLoading(false);
    }
  }

  onCleanup(() => {
    controller?.abort();
    clearInterval(timer);
    timer = undefined;
  });

  void load(false);

  return { data, loading, error, refresh: () => load(true) };
}
