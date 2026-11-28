import { createMemo, createSignal, Errored, For, Loading, Show, type Accessor } from "solid-js";
import { useParams } from "@solidjs/router";
import BanRow from "../../../components/BanRow";
import {
  errorMessage,
  fetchArchiveReport,
  ReaderApiError,
  type ArchiveReport,
  type ArchiveReportLog,
  type Ban,
} from "../../../api";
import { navHref } from "../../../config";

const NO_INTEL = {};

function LogCard(props: { title: string; log: ArchiveReportLog }) {
  return (
    <section class="report-card">
      <h2 class="report-card-title">{props.title}</h2>
      <Show
        when={props.log.issues.length > 0}
        fallback={<p class="blotter-empty">✓ No issues recorded.</p>}
      >
        <For each={props.log.issues}>
          {(issue) => (
            <div class="report-issue">
              <span class={`report-level report-level--${issue.level}`}>{issue.level}</span>
              <span class="report-count">{`×${issue.count}`}</span>
              <span class="report-source">{issue.source}</span>
              <p class="report-message">{issue.message}</p>
            </div>
          )}
        </For>
      </Show>
      <Show when={props.log.analysis}>
        <div class="report-analysis">
          <h3 class="report-analysis-title">AI Analysis</h3>
          <p>{props.log.analysis}</p>
        </div>
      </Show>
    </section>
  );
}

function ReportBody(props: { report: Accessor<ArchiveReport> }) {
  const [more, setMore] = createSignal<Ban[]>([]);
  const [moreFlag, setMoreFlag] = createSignal<boolean | null>(null);
  const [loading, setLoading] = createSignal(false);
  const [failure, setFailure] = createSignal<string | null>(null);

  const cs = () => [...props.report().bans.cs, ...more()];
  const hasMore = () => moreFlag() ?? props.report().bans.has_more;
  const total = () => props.report().bans.cf.length + props.report().bans.cs_total;

  async function loadMore() {
    if (loading()) return;
    setLoading(true);
    try {
      const page = await fetchArchiveReport(props.report().date, cs().length);
      setMore((rows) => [...rows, ...page.bans.cs]);
      setMoreFlag(page.bans.has_more && page.bans.cs.length > 0);
      setFailure(null);
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }

  return (
    <>
      <LogCard title="Docker Container Logs" log={props.report().docker} />
      <LogCard title="Network & Syslog" log={props.report().loki} />
      <section class="report-card blotter-section">
        <h2 class="report-card-title">
          {`Police Blotter (${total()} active ban${total() === 1 ? "" : "s"})`}
        </h2>
        <For each={props.report().bans.cf}>
          {(ban) => <BanRow ban={ban} intel={NO_INTEL} showHits />}
        </For>
        <For each={cs()}>{(ban) => <BanRow ban={ban} intel={NO_INTEL} />}</For>
        <Show when={failure()}>
          {(message) => <p class="blotter-cs-error" role="alert">{`Could not load more: ${message()}`}</p>}
        </Show>
        <Show when={hasMore()}>
          <button class="report-load-more" disabled={loading()} onClick={() => void loadMore()}>
            Load more
          </button>
        </Show>
      </section>
    </>
  );
}

/** Operational report for one archived day: logs, analysis and bans. */
export function ArchiveReportView(props: { date: string }) {
  const report = createMemo(() => fetchArchiveReport(props.date));
  return (
    <article class="archive-day-page">
      <p class="kicker">
        <a class="report-back" href={navHref(`/archive/${encodeURIComponent(props.date)}`)}>
          Back to the edition
        </a>
      </p>
      <h1 class="page-title">{`Operational report, ${props.date}`}</h1>
      <Errored
        fallback={(error, reset) => (
          <div class="archive-day-error" role="alert">
            <p>
              {error() instanceof ReaderApiError && (error() as ReaderApiError).status === 404
                ? `No operational report exists for ${props.date}.`
                : `Could not load this report: ${errorMessage(error())}`}
            </p>
            <button class="archive-retry" onClick={() => reset()}>Try again</button>
          </div>
        )}
      >
        <Loading fallback={<p class="archive-day-loading">Loading the report…</p>}>
          <ReportBody report={report} />
        </Loading>
      </Errored>
    </article>
  );
}

export default function ArchiveReportRoute() {
  const params = useParams();
  return <ArchiveReportView date={params.date ?? ""} />;
}
