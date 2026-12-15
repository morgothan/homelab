import { createMemo, For, Show } from "solid-js";
import {
  fetchWire,
  type Article,
  type Section,
  type WireDockerUpdate,
  type WireResponse,
  type WireSource,
} from "../api";
import StoryLayout from "../components/StoryLayout";
import { createLiveResource } from "../live";

/** The wire desk runs its checks hourly. */
const REFRESH_INTERVAL_MS = 3_600_000;

/** Group the non-lead articles by section, preserving first-appearance order. */
function groupArticles(articles: Article[]): Section[] {
  const groups: Section[] = [];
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

/** "2026-11-27 10:30 UTC", as shown in the wire masthead. */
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

interface SourceGroups {
  errors: WireSource[];
  updates: WireSource[];
  current: WireSource[];
  attention: WireSource[];
}

function groupSources(sources: WireSource[]): SourceGroups {
  const errors: WireSource[] = [];
  const updates: WireSource[] = [];
  const current: WireSource[] = [];
  for (const source of sources) {
    const kind = sourceKind(source);
    if (kind === "error") errors.push(source);
    else if (kind === "update") updates.push(source);
    else current.push(source);
  }
  return { errors, updates, current, attention: [...errors, ...updates] };
}

function WireStatusSummary(
  props: { grouped: SourceGroups; sourceCount: number; checkedAt: string },
) {
  return (
    <p class="wire-status-summary">
      {props.sourceCount} source{props.sourceCount === 1 ? "" : "s"} checked
      <Show when={checkTime(props.checkedAt)}>
        {(time) => <> at {time()}</>}
      </Show>
      <Show when={props.grouped.errors.length > 0}>
        {" · "}
        <span class="wire-status-fail">{props.grouped.errors.length} failed</span>
      </Show>
      <Show when={props.grouped.updates.length > 0}>
        {" · "}
        <span class="wire-status-warn">{props.grouped.updates.length} with updates</span>
      </Show>
      {" · "}
      {props.grouped.current.length} up to date
    </p>
  );
}

function WireSourceBlock(props: { source: WireSource }) {
  return (
    <div class="wire-status-block">
      <div class="wire-status-head">
        <span class="wire-status-name">{props.source.label}</span>
        <Show when={checkTime(props.source.ts)}>
          {(time) => <span class="wire-status-time">{time()}</span>}
        </Show>
      </div>
      <Show
        when={sourceKind(props.source) !== "error"}
        fallback={<p class="wire-status-failure">⚠ check failed: {props.source.error}</p>}
      >
        <div class="wire-update-list">
          <For each={props.source.updates}>
            {(update) => (
              <div class="wire-update-row">
                <span class="wire-update-pkg">{update.package}</span>
                <span class="wire-update-ver">{update.new_version}</span>
              </div>
            )}
          </For>
        </div>
      </Show>
    </div>
  );
}

function WireDockerBlock(props: { update: WireDockerUpdate }) {
  return (
    <div class="wire-status-block">
      <div class="wire-status-head">
        <span class="wire-status-name">
          <span class="wire-docker-label" title={props.update.howto}>
            {props.update.host}/{props.update.container}
          </span>
        </span>
      </div>
      <div class="wire-update-list">
        <div class="wire-update-row">
          <span class="wire-docker-image">{props.update.image}</span>
          <Show when={props.update.new_version}>
            <span class="wire-update-ver">
              <span class="wire-update-arrow">→</span> {props.update.new_version}
            </span>
          </Show>
        </div>
      </div>
    </div>
  );
}

/** Wire body: lead plus grouped articles, alerts above, status panels below. */
function WireBody(props: { wire: WireResponse }) {
  const groups = () => groupArticles(props.wire.articles.slice(1));
  const status = createMemo(() => groupSources(props.wire.sources));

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
            <StoryLayout
              date=""
              lead={first()}
              sections={groups()}
              linkArticles={false}
              idPrefix="wire-section"
            />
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
          <Show when={props.wire.sources.length > 0}>
            <WireStatusSummary
              grouped={status()}
              sourceCount={props.wire.sources.length}
              checkedAt={props.wire.checked_at}
            />

            <Show when={status().attention.length > 0}>
              <h3 class="wire-panel-subtitle">
                {status().errors.length > 0 ? "Needs Attention" : "Updates Available"}
              </h3>
              <For each={status().attention}>
                {(source) => <WireSourceBlock source={source} />}
              </For>
            </Show>
          </Show>

          <Show when={props.wire.docker_updates.length > 0}>
            <h3 class="wire-panel-subtitle">Image Updates</h3>
            <For each={props.wire.docker_updates}>
              {(update) => <WireDockerBlock update={update} />}
            </For>
          </Show>

          <Show when={status().current.length > 0}>
            <h3 class="wire-panel-subtitle">Up to Date</h3>
            <ul class="wire-clear-list">
              <For each={status().current}>
                {(source) => (
                  <li>
                    <span class="wire-clear-mark" aria-hidden="true">✓</span>
                    <span>{source.label}</span>
                  </li>
                )}
              </For>
            </ul>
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
