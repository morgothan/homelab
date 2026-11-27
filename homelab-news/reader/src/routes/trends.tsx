import { For, Show } from "solid-js";
import {
  fetchTrends,
  type Article,
  type TrendIntelligence,
  type TrendReport,
  type TrendsResponse,
} from "../api";
import { navHref } from "../config";
import { createLiveResource } from "../live";

/** The trend desk rebuilds its snapshot once an hour. */
const REFRESH_INTERVAL_MS = 3_600_000;

/** Measurement windows, ordered like the classic trends page. */
const WINDOWS = ["7d", "30d", "90d"] as const;

const PERIODIC_SECTIONS = [
  { key: "yearly", title: "Annual Reports", empty: "No annual reports yet." },
  { key: "monthly", title: "Monthly Reviews", empty: "No monthly reviews yet." },
  { key: "weekly", title: "Weekly Digests", empty: "No weekly digests yet." },
] as const;

/** "2026-11-27 00:00 UTC", matching the classic trend masthead. */
function generatedLabel(generatedAt: string): string {
  return generatedAt ? `${generatedAt.slice(0, 16).replace("T", " ")} UTC` : "unknown time";
}

function countLabel(count: number, singular: string, plural = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : plural}`;
}

/** Period reports carry their scope's key field; `period` is the human label when present. */
function reportLabel(report: TrendReport): string {
  return report.year ?? report.period ?? report.month ?? report.week_start ?? "";
}

function TrendArticle(props: { article: Article }) {
  return (
    <article class="trend-article">
      <p class="trend-article-kicker">{props.article.section}</p>
      <h3 class="trend-article-headline">{props.article.headline}</h3>
      <Show when={props.article.blurb}>
        <p class="trend-article-blurb">{props.article.blurb}</p>
      </Show>
    </article>
  );
}

function TrendReportBlock(props: { report: TrendReport; open: boolean }) {
  const bans = () => props.report.ban_summary ?? [];
  return (
    <details class="trend-report" open={props.open}>
      <summary class="trend-report-summary">
        <span class="trend-report-label">{reportLabel(props.report)}</span>
        <span class="trend-report-count">
          {countLabel(props.report.articles.length, "article")}
        </span>
      </summary>
      <div class="trend-report-body">
        <Show when={bans().length > 0}>
          <div class="trend-report-bans">
            <p class="trend-report-bans-title">Ban summary</p>
            <ul>
              <For each={bans()}>{(item) => <li class="trend-ban-item">{item}</li>}</For>
            </ul>
          </div>
        </Show>
        <div class="trend-report-articles">
          <For each={props.report.articles}>
            {(article) => <TrendArticle article={article} />}
          </For>
        </div>
      </div>
    </details>
  );
}

/** Newsroom analysis, measurements, findings, watchlist, and period reports. */
function TrendsBody(props: { response: TrendsResponse }) {
  return (
    <>
      <Show
        when={props.response.intelligence}
        fallback={
          <p class="trends-empty">
            The newsroom is preparing its first long-range analysis.
          </p>
        }
      >
        {(intelligence) => (
          <section class="trends-intelligence" aria-labelledby="trends-analysis-title">
            <header class="trends-section-head">
              <h2 class="trends-section-title" id="trends-analysis-title">
                Newsroom Analysis
              </h2>
              <span class="trends-section-meta">
                {`Generated ${generatedLabel(intelligence().generated_at)} · ` +
                  countLabel(intelligence().archive_range.editions, "edition")}
              </span>
            </header>
            <p class="trends-overview">{intelligence().overview}</p>
            <div class="trends-measurements">
              <For each={WINDOWS}>
                {(window) => (
                  <Show when={intelligence().measurements[window]}>
                    {(measurement) => (
                      <div class="trends-measurement">
                        <p class="trends-measurement-window">{`${window} measured`}</p>
                        <p class="trends-measurement-counts">
                          {`${countLabel(measurement().editions, "edition")} · ` +
                            countLabel(measurement().articles, "article")}
                        </p>
                        <Show when={measurement().top_sections[0]}>
                          {(section) => (
                            <p class="trends-measurement-section">
                              {`Most reported: ${section().section} (${section().articles})`}
                            </p>
                          )}
                        </Show>
                        <Show when={measurement().top_services[0]}>
                          {(service) => (
                            <p class="trends-measurement-events">
                              {`${countLabel(measurement().operational_events, "operational event")} ` +
                                `· most active: ${service().service} (${service().events})`}
                            </p>
                          )}
                        </Show>
                      </div>
                    )}
                  </Show>
                )}
              </For>
            </div>
            <Show when={intelligence().findings.length > 0}>
              <div class="trends-findings">
                <For each={intelligence().findings}>
                  {(finding) => (
                    <details class="trends-finding">
                      <summary class="trends-finding-summary">
                        <span class="trends-finding-window">
                          {`${finding.window} · ${finding.direction}`}
                        </span>
                        <span class="trends-finding-confidence">
                          {`${finding.confidence} confidence`}
                        </span>
                      </summary>
                      <div class="trends-finding-body">
                        <p class="trends-finding-title">{finding.title}</p>
                        <p class="trends-finding-text">{finding.summary}</p>
                        <Show when={finding.evidence_dates.length > 0}>
                          <p class="trends-finding-evidence">
                            Supporting editions:{" "}
                            <For each={finding.evidence_dates}>
                              {(date, index) => (
                                <>
                                  <Show when={index() > 0}> · </Show>
                                  <a class="trends-evidence-link" href={navHref(`/archive/${date}`)}>
                                    {date}
                                  </a>
                                </>
                              )}
                            </For>
                          </p>
                        </Show>
                      </div>
                    </details>
                  )}
                </For>
              </div>
            </Show>
            <Show when={intelligence().watchlist.length > 0}>
              <div class="trends-watchlist">
                <h3 class="trends-watchlist-title">What to watch next</h3>
                <ul>
                  <For each={intelligence().watchlist}>
                    {(item) => <li class="trends-watch-item">{item}</li>}
                  </For>
                </ul>
              </div>
            </Show>
          </section>
        )}
      </Show>

      <For each={PERIODIC_SECTIONS}>
        {(section) => {
          const reports = () => props.response.periodic[section.key];
          return (
            <section class={`trends-periodic trends-periodic--${section.key}`}>
              <header class="trends-section-head">
                <h2 class="trends-section-title">{section.title}</h2>
                <span class="trends-section-meta">
                  {countLabel(reports().length, "report")}
                </span>
              </header>
              <Show
                when={reports().length > 0}
                fallback={<p class="trends-periodic-empty">{section.empty}</p>}
              >
                <For each={reports()}>
                  {(report, index) => <TrendReportBlock report={report} open={index() === 0} />}
                </For>
              </Show>
            </section>
          );
        }}
      </For>
    </>
  );
}

/** Trends: cached intelligence, measurements, findings, and period reports. */
export default function TrendsPage() {
  const trends = createLiveResource(fetchTrends, { intervalMs: REFRESH_INTERVAL_MS });

  return (
    <article class="trends-page">
      <header class="page-intro">
        <p class="kicker">Trends</p>
        <h1 class="page-title">The long view.</h1>
        <p class="page-deck">
          Archive measurements and evidence-linked findings across 7, 30, and 90 day
          windows, followed by the year, month, and week in review.
        </p>
      </header>

      <Show when={trends.error()}>
        {(error) => (
          <div class="trends-error" role="alert">
            <p>Could not load trends: {error()}</p>
            <button class="trends-retry" onClick={() => void trends.refresh()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={trends.loading() && trends.data() === null}>
        <p class="trends-loading">Loading trends…</p>
      </Show>

      <Show when={trends.data()}>
        {(response) => <TrendsBody response={response()} />}
      </Show>
    </article>
  );
}
