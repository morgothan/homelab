import { createEffect, createSignal, For, onCleanup, Show } from "solid-js";
import { useParams } from "@solidjs/router";
import { errorMessage, fetchService, ReaderApiError, type ServiceEvent } from "../../api";
import { navHref } from "../../config";
import Sentinel from "../../components/Sentinel";

/** The ledger page rolls up once an hour. */
const REFRESH_INTERVAL_MS = 3_600_000;

/** Events fetched per sentinel page. */
const PAGE_SIZE = 100;

/** Unknown services are a missing page, not an error. */
function isMissing(error: unknown): boolean {
  return error instanceof ReaderApiError && (error.status === 404 || error.status === 400);
}

function dedupeEvents(rows: ServiceEvent[]): ServiceEvent[] {
  const seen = new Set<string>();
  return rows.filter((row) => {
    if (seen.has(row.event_id)) return false;
    seen.add(row.event_id);
    return true;
  });
}

const SEVERITY_BADGES: Record<string, { label: string; tone: string }> = {
  error: { label: "ERR", tone: "error" },
  warn: { label: "WRN", tone: "warn" },
  info: { label: "INFO", tone: "info" },
};

/** Compact badge label and tone; unknown severities keep their first letters. */
function severityBadge(severity: string): { label: string; tone: string } {
  return SEVERITY_BADGES[severity] ?? {
    label: severity ? severity.toUpperCase().slice(0, 4) : "?",
    tone: "unknown",
  };
}

/** "2026-11-27 12:00 UTC", matching the classic ledger rows. */
function observedLabel(observedAt: string): string {
  return observedAt ? `${observedAt.slice(0, 16).replace("T", " ")} UTC` : "";
}

/** `k=v` pairs with empty values dropped, bounded like the classic row detail. */
function attributeSummary(attributes: Record<string, unknown>): string {
  return Object.entries(attributes)
    .filter(([, value]) => value !== null && value !== undefined && value !== "")
    .map(([key, value]) => `${key}=${value}`)
    .join(", ")
    .slice(0, 220);
}

function countLabel(count: number, singular: string): string {
  return `${count} ${count === 1 ? singular : `${singular}s`}`;
}

/** One service's newest-first event timeline, paged by the sentinel. */
export function ServiceTimeline(props: { name: string }) {
  const [rows, setRows] = createSignal<ServiceEvent[]>([]);
  const [total, setTotal] = createSignal<number | null>(null);
  const [offset, setOffset] = createSignal(0);
  const [hasMore, setHasMore] = createSignal(false);
  const [loading, setLoading] = createSignal(true);
  const [missing, setMissing] = createSignal<string | null>(null);
  const [error, setError] = createSignal<string | null>(null);
  const [pageLoading, setPageLoading] = createSignal(false);
  const [pageError, setPageError] = createSignal<string | null>(null);
  let firstFlight: AbortController | undefined;
  let pageFlight: AbortController | undefined;
  let timer: NodeJS.Timeout | undefined;
  // A page that started before a reset must not append to the fresh rows.
  let generation = 0;

  async function loadFirst(showLoading: boolean): Promise<void> {
    const controller = new AbortController();
    firstFlight = controller;
    if (showLoading) {
      setLoading(true);
      setError(null);
    }
    try {
      const payload = await fetchService(props.name, 0, PAGE_SIZE, controller.signal);
      if (controller.signal.aborted) return;
      generation += 1;
      setRows(dedupeEvents(payload.events));
      setTotal(payload.total);
      setOffset(payload.events.length);
      setHasMore(payload.has_more);
      setMissing(null);
      setError(null);
      setPageError(null);
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (isMissing(failure)) {
        generation += 1;
        setMissing(props.name);
        setRows([]);
        setTotal(null);
        setOffset(0);
        setHasMore(false);
        setError(null);
      } else if (showLoading || total() === null) {
        setError(errorMessage(failure));
      }
    } finally {
      if (firstFlight === controller) firstFlight = undefined;
      setLoading(false);
    }
  }

  async function loadMore(): Promise<void> {
    if (pageLoading() || !hasMore() || missing() !== null || error() !== null) return;
    const start = generation;
    const controller = new AbortController();
    pageFlight = controller;
    const pageOffset = offset();
    setPageLoading(true);
    try {
      const page = await fetchService(props.name, pageOffset, PAGE_SIZE, controller.signal);
      if (controller.signal.aborted || start !== generation) return;
      setRows((rows) => dedupeEvents([...rows, ...page.events]));
      setTotal(page.total);
      setOffset(pageOffset + page.events.length);
      setHasMore(page.has_more);
      setPageError(null);
    } catch (failure) {
      if (controller.signal.aborted) return;
      setPageError(errorMessage(failure));
    } finally {
      if (pageFlight === controller) pageFlight = undefined;
      setPageLoading(false);
    }
  }

  // A service swap resets every row and cancels any request for the old name.
  createEffect(
    () => props.name,
    () => {
      firstFlight?.abort();
      pageFlight?.abort();
      generation += 1;
      setRows([]);
      setTotal(null);
      setOffset(0);
      setHasMore(false);
      setMissing(null);
      setError(null);
      setPageError(null);
      setLoading(true);
      void loadFirst(true);
    },
  );

  timer = setInterval(() => void loadFirst(false), REFRESH_INTERVAL_MS);

  onCleanup(() => {
    clearInterval(timer);
    firstFlight?.abort();
    pageFlight?.abort();
  });

  return (
    <article class="service-page">
      <p class="kicker">
        <a class="service-back" href={navHref("/services")}>
          Services
        </a>
      </p>

      <Show when={missing()}>
        {(name) => (
          <div class="service-missing">
            <h1 class="page-title">Service not found.</h1>
            <p class="page-deck">{`No events recorded for ${name()}.`}</p>
            <p class="service-missing-back">
              <a href={navHref("/services")}>Back to services</a>
            </p>
          </div>
        )}
      </Show>

      <Show when={error()}>
        {(message) => (
          <div class="service-error" role="alert">
            <p>{`Could not load ${props.name}: ${message()}`}</p>
            <button class="service-retry" onClick={() => void loadFirst(true)}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={loading() && total() === null && missing() === null}>
        <p class="service-loading">Loading the timeline…</p>
      </Show>

      <Show when={missing() === null && total() !== null}>
        <header class="service-head">
          <h1 class="page-title">{props.name}</h1>
          <p class="service-total">
            {`${countLabel(total() ?? 0, "event")} in the last 90 days`}
          </p>
        </header>

        <ol class="service-events">
          <For each={rows()}>
            {(event) => {
              const badge = severityBadge(event.severity);
              return (
                <li class="service-event">
                  <span class={`severity-badge severity-${badge.tone}`}>{badge.label}</span>
                  <span class="service-event-time">{observedLabel(event.observed_at)}</span>
                  <span class="service-event-type">{event.event_type}</span>
                  <span class="service-event-detail">
                    {attributeSummary(event.attributes ?? {})}
                  </span>
                </li>
              );
            }}
          </For>
        </ol>

        <Show when={pageError()}>
          {(message) => (
            <div class="service-page-error" role="alert">
              <p>{`Could not load more events: ${message()}`}</p>
              <button class="service-retry" onClick={() => void loadMore()}>
                Try again
              </button>
            </div>
          )}
        </Show>

        <Show when={hasMore() && pageError() === null}>
          <Sentinel
            onVisible={() => void loadMore()}
            disabled={() => pageLoading() || pageError() !== null}
            label="Loading more events…"
          />
        </Show>
      </Show>
    </article>
  );
}

/** Route wrapper: the service name comes from the filesystem route. */
export default function ServiceTimelineRoute() {
  const params = useParams();
  return <ServiceTimeline name={params.name ?? ""} />;
}
