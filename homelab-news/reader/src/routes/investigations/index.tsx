import { createSignal, For, onCleanup, onSettled, Show } from "solid-js";
import {
  errorMessage,
  fetchInvestigationGroup,
  fetchInvestigations,
  type InvestigationGroupSummary,
  type InvestigationReport,
} from "../../api";
import InvestigationAnalysis from "../../components/InvestigationAnalysis";
import Sentinel from "../../components/Sentinel";

/** Group summaries fetched per list page. */
const PAGE_SIZE = 20;

/** Reports fetched per group page. */
const GROUP_PAGE_SIZE = 50;

function countLabel(count: number, singular: string): string {
  return `${count} ${count === 1 ? singular : `${singular}s`}`;
}

/** "2026-11-27 12:34 UTC", matching the classic investigation rows. */
function investigatedLabel(investigatedAt: string): string {
  return investigatedAt ? `${investigatedAt.slice(0, 16).replace("T", " ")} UTC` : "";
}

/** Confidence and filing time for a group's newest report. */
function summaryMeta(latest: { confidence: string; investigated_at: string }): string {
  const parts = [
    latest.confidence ? `${latest.confidence} confidence` : "",
    investigatedLabel(latest.investigated_at),
  ].filter(Boolean);
  return parts.join(" · ");
}

/** Pages can overlap when the archive grows; append by report id without duplicates. */
function dedupeReports(rows: InvestigationReport[]): InvestigationReport[] {
  const seen = new Set<string>();
  return rows.filter((row) => {
    if (seen.has(row.id)) return false;
    seen.add(row.id);
    return true;
  });
}

function dedupeGroups(groups: InvestigationGroupSummary[]): InvestigationGroupSummary[] {
  const seen = new Set<string>();
  return groups.filter((group) => {
    if (seen.has(group.group_id)) return false;
    seen.add(group.group_id);
    return true;
  });
}

/** Reports behind one expanded group, loaded on first open and paged by the sentinel. */
function InvestigationGroupRow(props: { summary: InvestigationGroupSummary }) {
  const [open, setOpen] = createSignal(false);
  const [reports, setReports] = createSignal<InvestigationReport[] | null>(null);
  const [offset, setOffset] = createSignal(0);
  const [hasMore, setHasMore] = createSignal(false);
  const [loading, setLoading] = createSignal(false);
  const [error, setError] = createSignal<string | null>(null);
  const [pageLoading, setPageLoading] = createSignal(false);
  const [pageError, setPageError] = createSignal<string | null>(null);
  let firstFlight: AbortController | undefined;
  let pageFlight: AbortController | undefined;
  // Signal writes commit on flush, so same-tick reopen guards need a plain flag.
  let firstInFlight = false;

  async function loadFirst(): Promise<void> {
    const controller = new AbortController();
    firstFlight = controller;
    firstInFlight = true;
    setLoading(true);
    setError(null);
    try {
      const payload = await fetchInvestigationGroup(
        props.summary.group_id,
        0,
        GROUP_PAGE_SIZE,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setReports(dedupeReports(payload.reports));
      setOffset(payload.reports.length);
      setHasMore(payload.has_more);
      setPageError(null);
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    } finally {
      if (firstFlight === controller) firstFlight = undefined;
      firstInFlight = false;
      setLoading(false);
    }
  }

  async function loadMore(): Promise<void> {
    if (pageLoading() || !hasMore() || error() !== null) return;
    const rows = reports();
    if (rows === null) return;
    const controller = new AbortController();
    pageFlight = controller;
    const start = offset();
    setPageLoading(true);
    try {
      const page = await fetchInvestigationGroup(
        props.summary.group_id,
        start,
        GROUP_PAGE_SIZE,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setReports(dedupeReports([...rows, ...page.reports]));
      setOffset(start + page.reports.length);
      setHasMore(page.has_more);
      setPageError(null);
    } catch (failure) {
      if (!controller.signal.aborted) setPageError(errorMessage(failure));
    } finally {
      if (pageFlight === controller) pageFlight = undefined;
      setPageLoading(false);
    }
  }

  function toggle(): void {
    const next = !open();
    setOpen(next);
    // A group loads its first page once; reopening keeps what is already shown.
    if (next && reports() === null && error() === null && !firstInFlight) void loadFirst();
  }

  onCleanup(() => {
    firstFlight?.abort();
    pageFlight?.abort();
  });

  return (
    <li class="investigation-group">
      <button
        class="investigation-group-summary"
        type="button"
        aria-expanded={open() ? "true" : "false"}
        onClick={toggle}
      >
        <span class="investigation-group-count">
          {countLabel(props.summary.count, "report")}
        </span>
        <span class="investigation-group-headline">{props.summary.latest.headline}</span>
        <span class="investigation-group-meta">{summaryMeta(props.summary.latest)}</span>
      </button>

      <Show when={open()}>
        <div class="investigation-group-body">
          <Show when={loading() && reports() === null}>
            <p class="investigation-group-loading">Loading reports…</p>
          </Show>

          <Show when={error()}>
            {(message) => (
              <div class="investigation-group-error" role="alert">
                <p>{`Could not load this group's reports: ${message()}`}</p>
                <button class="investigation-retry" onClick={() => void loadFirst()}>
                  Try again
                </button>
              </div>
            )}
          </Show>

          <Show when={reports()}>
            {(rows) => (
              <>
                <For each={rows()}>
                  {(report) => <InvestigationAnalysis report={report} />}
                </For>

                <Show when={pageError()}>
                  {(message) => (
                    <div class="investigation-group-error" role="alert">
                      <p>{`Could not load more reports: ${message()}`}</p>
                      <button class="investigation-retry" onClick={() => void loadMore()}>
                        Try again
                      </button>
                    </div>
                  )}
                </Show>

                <Show when={hasMore() && pageError() === null}>
                  <Sentinel
                    onVisible={() => void loadMore()}
                    disabled={() => pageLoading() || pageError() !== null}
                    label="Loading more reports…"
                  />
                </Show>
              </>
            )}
          </Show>
        </div>
      </Show>
    </li>
  );
}

/** Investigations: grouped reports, newest incident first, each group expandable. */
export default function InvestigationsPage() {
  const [groups, setGroups] = createSignal<InvestigationGroupSummary[]>([]);
  const [offset, setOffset] = createSignal(0);
  const [total, setTotal] = createSignal<number | null>(null);
  const [loading, setLoading] = createSignal(true);
  const [error, setError] = createSignal<string | null>(null);
  const [pageLoading, setPageLoading] = createSignal(false);
  const [pageError, setPageError] = createSignal<string | null>(null);
  let firstFlight: AbortController | undefined;
  let pageFlight: AbortController | undefined;

  async function loadFirst(): Promise<void> {
    const controller = new AbortController();
    firstFlight = controller;
    setLoading(true);
    setError(null);
    try {
      const payload = await fetchInvestigations(0, PAGE_SIZE, controller.signal);
      if (controller.signal.aborted) return;
      setGroups(dedupeGroups(payload.groups));
      setOffset(payload.groups.length);
      setTotal(payload.total);
      setPageError(null);
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    } finally {
      if (firstFlight === controller) firstFlight = undefined;
      setLoading(false);
    }
  }

  async function loadMore(): Promise<void> {
    if (pageLoading() || error() !== null) return;
    const count = total();
    if (count === null || offset() >= count) return;
    const controller = new AbortController();
    pageFlight = controller;
    const start = offset();
    setPageLoading(true);
    try {
      const page = await fetchInvestigations(start, PAGE_SIZE, controller.signal);
      if (controller.signal.aborted) return;
      setGroups((known) => dedupeGroups([...known, ...page.groups]));
      setOffset(start + page.groups.length);
      setTotal(page.total);
      setPageError(null);
    } catch (failure) {
      if (!controller.signal.aborted) setPageError(errorMessage(failure));
    } finally {
      if (pageFlight === controller) pageFlight = undefined;
      setPageLoading(false);
    }
  }

  onSettled(() => {
    void loadFirst();
    return () => {
      firstFlight?.abort();
      pageFlight?.abort();
    };
  });

  const sentinelDisabled = () => pageLoading() || pageError() !== null;

  return (
    <article class="investigations-page">
      <header class="page-intro">
        <p class="kicker">Investigations</p>
        <h1 class="page-title">The investigations desk.</h1>
        <p class="page-deck">
          Automatic triage of recurring incidents, grouped by likely root cause and
          expanded report by report.
        </p>
      </header>

      <Show when={error()}>
        {(message) => (
          <div class="investigations-error" role="alert">
            <p>{`Could not load investigations: ${message()}`}</p>
            <button class="investigations-retry" onClick={() => void loadFirst()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={loading() && total() === null}>
        <p class="investigations-loading">Loading investigations…</p>
      </Show>

      <Show when={total() !== null && total() === 0}>
        <p class="investigations-empty">No investigations have been filed yet.</p>
      </Show>

      <Show when={groups().length > 0}>
        <p class="investigations-summary">
          {`${countLabel(total() ?? groups().length, "incident")} under investigation`}
        </p>
        <ol class="investigation-groups">
          <For each={groups()}>
            {(group) => <InvestigationGroupRow summary={group} />}
          </For>
        </ol>
      </Show>

      <Show when={pageError()}>
        {(message) => (
          <div class="investigations-page-error" role="alert">
            <p>{`Could not load more investigations: ${message()}`}</p>
            <button class="investigations-retry" onClick={() => void loadMore()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show
        when={!loading() && error() === null && pageError() === null &&
          total() !== null && offset() < (total() ?? 0)}
      >
        <Sentinel
          onVisible={() => void loadMore()}
          disabled={sentinelDisabled}
          label="Loading more investigations…"
        />
      </Show>
    </article>
  );
}
