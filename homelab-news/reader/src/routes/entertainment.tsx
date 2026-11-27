import { For, Show } from "solid-js";
import {
  fetchEntertainment,
  type DupeGroup,
  type LangFlag,
  type MediaAddition,
} from "../api";
import { navHref } from "../config";
import { createLiveResource } from "../live";

/** The media desk runs its checks hourly. */
const REFRESH_INTERVAL_MS = 3_600_000;

/** Keep absolute links as-is; mount-relative API links gain the reader base. */
function additionHref(href: string): string {
  return /^[a-z][a-z0-9+.-]*:/i.test(href) || href.startsWith("//") ? href : navHref(href);
}

/** "S01E02", padded like the classic library report. */
function episodeLabel(season: number, episode: number): string {
  return `S${String(season).padStart(2, "0")}E${String(episode).padStart(2, "0")}`;
}

/** Paths repeated across copies of one episode, without duplicates. */
function uniquePaths(group: DupeGroup): string[] {
  return [...new Set(group.episodes.map((episode) => episode.path))];
}

function countLabel(count: number, singular: string, plural = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : plural}`;
}

function AdditionList(props: { additions: MediaAddition[] }) {
  return (
    <Show
      when={props.additions.length > 0}
      fallback={<p class="media-additions-empty">No new media added in the past 7 days.</p>}
    >
      <ul class="media-addition-list">
        <For each={props.additions}>
          {(addition) => (
            <li class="media-addition">
              <Show
                when={addition.href}
                fallback={<span class="media-addition-title">{addition.title}</span>}
              >
                {(href) => (
                  <a class="media-addition-link" href={additionHref(href())}>
                    {addition.title}
                  </a>
                )}
              </Show>
            </li>
          )}
        </For>
      </ul>
    </Show>
  );
}

function DupeRow(props: { group: DupeGroup }) {
  const labels = [
    ...new Set(
      props.group.episodes.map(
        (episode) => `${episodeLabel(episode.season, episode.episode)} “${episode.title}”`,
      ),
    ),
  ];
  return (
    <div class="scan-dupe">
      <p class="scan-dupe-series">{props.group.series}</p>
      <p class="scan-dupe-episodes">{labels.join(", ")}</p>
      <For each={uniquePaths(props.group)}>
        {(path) => <p class="scan-path">{path}</p>}
      </For>
    </div>
  );
}

function LangRow(props: { flag: LangFlag }) {
  return (
    <div class="scan-lang">
      <p class="scan-lang-label">
        {props.flag.series} {episodeLabel(props.flag.season, props.flag.episode)}
      </p>
      <p class="scan-lang-detail">
        {`“${props.flag.title}” — expected ${props.flag.expected_lang}, found ${props.flag.actual_lang}`}
      </p>
      <p class="scan-path">{props.flag.path}</p>
    </div>
  );
}

/** Arts & Entertainment: recent arrivals and the media-library scan. */
export default function EntertainmentPage() {
  const entertainment = createLiveResource(fetchEntertainment, {
    intervalMs: REFRESH_INTERVAL_MS,
  });

  return (
    <article class="entertainment-page">
      <header class="page-intro">
        <p class="kicker">Arts &amp; Entertainment</p>
        <h1 class="page-title">New to the library.</h1>
        <p class="page-deck">
          Recent media arrivals, followed by the library report on duplicate episodes
          and wrong audio languages.
        </p>
      </header>

      <Show when={entertainment.error()}>
        {(error) => (
          <div class="entertainment-error" role="alert">
            <p>Could not load entertainment: {error()}</p>
            <button class="entertainment-retry" onClick={() => void entertainment.refresh()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={entertainment.loading() && entertainment.data() === null}>
        <p class="entertainment-loading">Loading entertainment…</p>
      </Show>

      <Show when={entertainment.data()}>
        {(response) => (
          <>
            <section class="media-additions" aria-labelledby="media-additions-title">
              <h2 class="media-additions-title" id="media-additions-title">
                New Additions
              </h2>
              <AdditionList additions={response().additions} />
            </section>

            <section class="library-scan" aria-labelledby="library-scan-title">
              <Show
                when={response().library_scan}
                fallback={<p class="library-scan-empty">No scan has run yet.</p>}
              >
                {(scan) => (
                  <>
                    <header class="library-scan-head">
                      <h2 class="library-scan-title" id="library-scan-title">
                        Media Library Report
                      </h2>
                      <span class="library-scan-meta">
                        last scanned {scan().generated_at}
                      </span>
                    </header>

                    <div class="scan-section">
                      <h3 class="scan-section-name">
                        Duplicate-Content Episodes —{" "}
                        {countLabel(scan().confirmed_dupes.length, "group")}
                      </h3>
                      <Show
                        when={scan().confirmed_dupes.length > 0}
                        fallback={<p class="scan-empty">✓ None found.</p>}
                      >
                        <For each={scan().confirmed_dupes}>
                          {(group) => <DupeRow group={group} />}
                        </For>
                      </Show>
                    </div>

                    <div class="scan-section">
                      <h3 class="scan-section-name">
                        Wrong Audio-Language Episodes —{" "}
                        {countLabel(scan().lang_flags.length, "file")}
                      </h3>
                      <Show
                        when={scan().lang_flags.length > 0}
                        fallback={<p class="scan-empty">✓ None found.</p>}
                      >
                        <For each={scan().lang_flags}>
                          {(flag) => <LangRow flag={flag} />}
                        </For>
                      </Show>
                    </div>
                  </>
                )}
              </Show>
            </section>
          </>
        )}
      </Show>
    </article>
  );
}
