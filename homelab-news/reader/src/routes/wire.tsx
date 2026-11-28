import { For, Show } from "solid-js";
import {
  fetchWire,
  type Article,
  type WireDockerUpdate,
  type WireResponse,
  type WireSource,
} from "../api";
import { sectionKicker } from "../kickers";
import { createLiveResource } from "../live";

/** The wire desk runs its checks hourly. */
const REFRESH_INTERVAL_MS = 3_600_000;

interface SectionGroup {
  name: string;
  articles: Article[];
}

/** Group the non-lead articles by section, preserving first-appearance order. */
function groupArticles(articles: Article[]): SectionGroup[] {
  const groups: SectionGroup[] = [];
  const indexes = new Map<string, number>();
  for (const article of articles) {
    const name = article.section || "City Hall";
    const index = indexes.get(name);
    if (index === undefined) {
      indexes.set(name, groups.length);
      groups.push({ name, articles: [article] });
    } else {
      groups[index].articles.push(article);
    }
  }
  return groups;
}

/** "2026-11-27 10:30 UTC", matching the classic wire masthead. */
function checkedAtText(checkedAt: string): string {
  return checkedAt ? `${checkedAt.slice(0, 16).replace("T", " ")} UTC` : "";
}

/** Clock portion of a source check timestamp. */
function checkTime(ts: string): string {
  return ts.length >= 16 ? ts.slice(11, 16) : "";
}

type SourceKind = "error" | "update" | "current";

function sourceKind(source: WireSource): SourceKind {
  if (source.status === "error") return "error";
  return source.updates.length > 0 ? "update" : "current";
}

function sourceDetail(source: WireSource): string {
  if (source.status === "error") return `⚠ check failed: ${source.error}`;
  if (source.updates.length > 0) {
    return source.updates.map((update) => `${update.package} → ${update.new_version}`).join(" · ");
  }
  return "✓ current";
}

function WireArticle(props: { article: Article; kicker: string; lead?: boolean }) {
  return (
    <article
      class={`wire-article ${props.lead ? "wire-article--lead wire-lead" : "wire-article--column"}`}
    >
      <p class="wire-kicker">{props.kicker}</p>
      <Show
        when={props.lead}
        fallback={<h3 class="wire-headline">{props.article.headline}</h3>}
      >
        <h2 class="wire-headline">{props.article.headline}</h2>
      </Show>
      <Show when={props.article.blurb}>
        <p class="wire-blurb">{props.article.blurb}</p>
      </Show>
    </article>
  );
}

/** Wire body: lead plus grouped articles, alerts above, status panels below. */
function WireBody(props: { wire: WireResponse }) {
  const groups = () => groupArticles(props.wire.articles.slice(1));

  return (
    <>
      <Show when={props.wire.alerts.length > 0}>
        <section class="wire-alerts" aria-labelledby="wire-alerts-title">
          <h2 class="wire-panel-title" id="wire-alerts-title">
            Alerts
          </h2>
          <ul class="wire-alert-list">
            <For each={props.wire.alerts}>
              {(alert) => <li class="wire-alert">{alert}</li>}
            </For>
          </ul>
        </section>
      </Show>

      <Show
        when={props.wire.articles[0]}
        fallback={<p class="wire-pending">The wire desk is compiling the next bulletin…</p>}
      >
        {(first) => (
          <div class="wire-articles">
            <WireArticle article={first()} kicker="Lead Story" lead />
            <div class="wire-sections">
              <For each={groups()}>
                {(group) => (
                  <section class="wire-section" aria-label={group.name}>
                    <h2 class="wire-section-name">{group.name}</h2>
                    <For each={group.articles}>
                      {(article, articleIndex) => (
                        <WireArticle
                          article={article}
                          kicker={sectionKicker(group.name, articleIndex())}
                        />
                      )}
                    </For>
                  </section>
                )}
              </For>
            </div>
          </div>
        )}
      </Show>

      <section class="wire-status" aria-labelledby="wire-status-title">
        <h2 class="wire-panel-title" id="wire-status-title">
          Sources &amp; Status
        </h2>
        <Show
          when={props.wire.sources.length > 0 || props.wire.docker_updates.length > 0}
          fallback={<p class="wire-status-empty">No update data yet — checks have not run.</p>}
        >
          <For each={props.wire.sources}>
            {(source) => (
              <div class={`wire-source wire-source--${sourceKind(source)}`}>
                <span class="wire-source-label">
                  {source.label}
                  <Show when={checkTime(source.ts)}>
                    <span class="wire-source-time"> — {checkTime(source.ts)}</span>
                  </Show>
                </span>
                <span class="wire-source-detail">{sourceDetail(source)}</span>
              </div>
            )}
          </For>

          <Show when={props.wire.docker_updates.length > 0}>
            <h3 class="wire-panel-subtitle">Image Updates</h3>
            <For each={props.wire.docker_updates}>
              {(update: WireDockerUpdate) => (
                <div class="wire-docker">
                  <span class="wire-docker-label" title={update.howto}>
                    {update.host}/{update.container}
                  </span>
                  <span class="wire-docker-image">
                    {update.image}
                    {update.new_version ? ` → ${update.new_version}` : ""}
                  </span>
                </div>
              )}
            </For>
          </Show>
        </Show>
      </section>
    </>
  );
}

/** Wire Reports: articles, source checks, Docker updates, alerts; hourly poll. */
export default function WirePage() {
  const wire = createLiveResource(fetchWire, { intervalMs: REFRESH_INTERVAL_MS });

  return (
    <article class="wire-page">
      <header class="page-intro">
        <p class="kicker">Wire Reports</p>
        <h1 class="page-title">Software intelligence, checked hourly.</h1>
        <p class="page-deck">
          Bulletins from the software desk, plus every source check and image update
          waiting on the stack.
        </p>
        <p class="wire-checked">
          Last checked {checkedAtText(wire.data()?.checked_at ?? "") || "pending"}
        </p>
      </header>

      <Show when={wire.error()}>
        {(error) => (
          <div class="wire-error" role="alert">
            <p>Could not load the wire: {error()}</p>
            <button class="wire-retry" onClick={() => void wire.refresh()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={wire.loading() && wire.data() === null}>
        <p class="wire-loading">Loading the wire…</p>
      </Show>

      <Show when={wire.data()}>
        {(response) => <WireBody wire={response()} />}
      </Show>
    </article>
  );
}
