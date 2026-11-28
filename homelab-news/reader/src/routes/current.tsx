import { Show } from "solid-js";
import EditionBlock from "../components/EditionBlock";
import { fetchCurrent, type CurrentResponse } from "../api";
import { createLiveResource } from "../live";

/** Fallback cadence when the report does not advertise one. */
const FALLBACK_INTERVAL_MS = 900_000;

/** The report's refresh cadence in seconds, converted to milliseconds. */
function refreshMillis(response: CurrentResponse): number {
  const seconds = response.refresh_interval;
  return Number.isFinite(seconds) && seconds > 0 ? seconds * 1000 : FALLBACK_INTERVAL_MS;
}

/** "2026-11-27 12:00 UTC", matching the classic rolling masthead. */
function builtAtText(builtAt: string): string {
  return builtAt ? `${builtAt.slice(0, 16).replace("T", " ")} UTC` : "";
}

/** Current Events: the rolling edition, polled on the report's own cadence. */
export default function CurrentPage() {
  const current = createLiveResource(fetchCurrent, {
    interval: refreshMillis,
    fallbackIntervalMs: FALLBACK_INTERVAL_MS,
  });

  return (
    <article class="current-page">
      <header class="page-intro">
        <p class="kicker">Current Events</p>
        <h1 class="page-title">The rolling edition.</h1>
        <p class="page-deck">
          A continuously rebuilt report on the homelab's current story; it refreshes
          on the cadence the desk advertises.
        </p>
      </header>

      <Show when={current.error()}>
        {(error) => (
          <div class="current-error" role="alert">
            <p>Could not load the current edition: {error()}</p>
            <button class="current-retry" onClick={() => void current.refresh()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={current.loading() && current.data() === null}>
        <p class="current-loading">Loading the rolling edition…</p>
      </Show>

      <Show when={current.data()}>
        {(response) => (
          <Show
            when={response().edition}
            fallback={<p class="current-empty">No rolling edition has been built yet.</p>}
          >
            {(edition) => (
              <>
                <Show when={builtAtText(response().built_at)}>
                  <p class="current-built">Last built {builtAtText(response().built_at)}</p>
                </Show>
                <EditionBlock edition={edition()} linkArticles={false} />
              </>
            )}
          </Show>
        )}
      </Show>
    </article>
  );
}
