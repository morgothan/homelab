import { createMemo, Errored, For, Loading, Show, type Accessor } from "solid-js";
import {
  errorMessage,
  fetchArchiveIndex,
  type ArchiveIndexResponse,
  type ArchiveMonth,
} from "../../api";
import { navHref } from "../../config";
import { shortDate } from "../../dates";

/** Months newest-first, and the newest month open; API order is not trusted. */
function normalizedMonths(index: ArchiveIndexResponse): ArchiveMonth[] {
  return index.months
    .slice()
    .sort((left, right) => right.month.localeCompare(left.month))
    .map((month) => ({
      ...month,
      editions: month.editions
        .slice()
        .sort((left, right) => right.date.localeCompare(left.date)),
    }));
}

function editionCount(count: number): string {
  return `${count} ${count === 1 ? "edition" : "editions"}`;
}

function storyCount(count: number): string {
  return `${count} ${count === 1 ? "story" : "stories"}`;
}

/** Month groups and their day rows; reads the index inside the Loading boundary. */
function ArchiveIndexList(props: { index: Accessor<ArchiveIndexResponse> }) {
  const months = createMemo(() => normalizedMonths(props.index()));

  return (
    <Show
      when={months().length > 0}
      fallback={<p class="archive-empty">No editions have been archived yet.</p>}
    >
      <ol class="archive-months">
        <For each={months()}>
          {(month, index) => (
            <li class="archive-month">
              <details open={index() === 0}>
                <summary class="archive-month-summary">
                  <span class="archive-month-label">{month.label}</span>
                  <span class="archive-month-count">{editionCount(month.editions.length)}</span>
                </summary>
                <ol class="archive-days">
                  <For each={month.editions}>
                    {(entry) => (
                      <li class="archive-day">
                        <a class="archive-day-link" href={navHref(`/archive/${entry.date}`)}>
                          <span class="archive-day-date">{shortDate(entry.date)}</span>
                          <span class="archive-day-headline">{entry.headline}</span>
                          <span class="archive-day-count">{storyCount(entry.article_count)}</span>
                        </a>
                      </li>
                    )}
                  </For>
                </ol>
              </details>
            </li>
          )}
        </For>
      </ol>
    </Show>
  );
}

/** Archive browser: one index fetch, then a lazy day projection per click. */
export default function ArchivePage() {
  const index = createMemo(() => fetchArchiveIndex());

  return (
    <article class="archive-page">
      <header class="archive-intro">
        <p class="kicker">Archive</p>
        <h1 class="page-title">Every edition, month by month.</h1>
        <p class="page-deck">Browse past editions by day; each day opens its published stories.</p>
      </header>

      <Errored
        fallback={(error, reset) => (
          <div class="archive-error" role="alert">
            <p>Could not load the archive: {errorMessage(error())}</p>
            <button class="archive-retry" onClick={() => reset()}>
              Try again
            </button>
          </div>
        )}
      >
        <Loading fallback={<p class="archive-loading">Loading the archive…</p>}>
          <ArchiveIndexList index={index} />
        </Loading>
      </Errored>
    </article>
  );
}
