import { createMemo, Errored, For, Loading, Show, type Accessor } from "solid-js";
import { useParams } from "@solidjs/router";
import EditionBlock from "../../../components/EditionBlock";
import {
  errorMessage,
  fetchArchiveDay,
  ReaderApiError,
  type Edition,
  type InvestigationSummary,
} from "../../../api";
import { navHref } from "../../../config";
import { shortDate } from "../../../dates";

/** Unknown or malformed dates read as a missing edition. */
function isMissing(error: unknown): boolean {
  return error instanceof ReaderApiError && (error.status === 404 || error.status === 400);
}

function text(value: unknown): string {
  return value === null || value === undefined ? "" : String(value);
}

/** Metadata line tolerating missing nullable fields from the projection. */
function investigationMeta(investigation: InvestigationSummary): string {
  const investigatedAt = text(investigation.investigated_at).slice(0, 10);
  return [
    text(investigation.confidence),
    text(investigation.status),
    investigatedAt ? shortDate(investigatedAt) : "",
  ]
    .filter((part) => part.length > 0)
    .join(" · ");
}

/** Article-only day view: edition blocks plus investigation summaries. */
function EditionBody(props: { edition: Accessor<Edition> }) {
  const empty = () =>
    props.edition().lead === null &&
    props.edition().sections.every((section) => section.articles.length === 0) &&
    props.edition().investigations.length === 0;

  return (
    <>
      <Show when={!empty()} fallback={<p class="archive-day-empty">This edition has no articles.</p>}>
        <EditionBlock edition={props.edition()} />

        <Show when={props.edition().investigations.length > 0}>
          <section class="archive-day-investigations" aria-labelledby="archive-day-investigations">
            <h2 class="archive-day-section-name" id="archive-day-investigations">
              Investigations
            </h2>
            <For each={props.edition().investigations}>
              {(investigation) => (
                <details class="investigation-card">
                  <summary class="investigation-summary">
                    <span class="investigation-headline">{investigation.headline}</span>
                    <span class="investigation-meta">{investigationMeta(investigation)}</span>
                  </summary>
                  <p class="investigation-note">
                    See the{" "}
                    <a class="investigation-link" href={navHref("/investigations")}>
                      investigations archive
                    </a>{" "}
                    for the full report.
                  </p>
                </details>
              )}
            </For>
          </section>
        </Show>
      </Show>

      <Show when={!props.edition().live}>
        <p class="archive-day-full">
          <a
            class="archive-full-report"
            href={navHref(`/archive/${encodeURIComponent(props.edition().date)}/report`)}
          >
            Full operational report
          </a>
        </p>
      </Show>
    </>
  );
}

/** One archived day: a single article-only projection fetch. */
export function ArchiveDay(props: { date: string }) {
  const edition = createMemo(() => fetchArchiveDay(props.date));

  return (
    <article class="archive-day-page">
      <p class="kicker">
        <a class="archive-back" href={navHref("/archive")}>
          Archive
        </a>
      </p>

      <Errored
        fallback={(error, reset) =>
          isMissing(error()) ? (
            <div class="archive-day-missing">
              <h1 class="page-title">Edition not found.</h1>
              <p class="page-deck">No edition has been published for {props.date}.</p>
              <p class="archive-day-back">
                <a href={navHref("/archive")}>Back to the archive</a>
              </p>
            </div>
          ) : (
            <div class="archive-day-error" role="alert">
              <p>Could not load this edition: {errorMessage(error())}</p>
              <button class="archive-retry" onClick={() => reset()}>
                Try again
              </button>
            </div>
          )
        }
      >
        <Loading fallback={<p class="archive-day-loading">Loading the edition…</p>}>
          <EditionBody edition={edition} />
        </Loading>
      </Errored>
    </article>
  );
}

/** Route wrapper: the date segment comes from the filesystem route. */
export default function ArchiveDayRoute() {
  const params = useParams();
  return <ArchiveDay date={params.date ?? ""} />;
}
