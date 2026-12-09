import { createEffect, createSignal, onCleanup, Show } from "solid-js";
import { useParams, useSearchParams } from "@solidjs/router";
import {
  errorMessage,
  fetchInvestigationStatus,
  startInvestigation,
  type InvestigationReport,
  type InvestigationStory,
} from "../../api";
import { navHref } from "../../config";
import InvestigationAnalysis from "../../components/InvestigationAnalysis";

/** Poll cadence for queued or running investigations. */
const POLL_INTERVAL_MS = 2000;

/** The desk's progress states before a report (or refusal) arrives. */
type Phase =
  | "starting"
  | "queued"
  | "running"
  | "complete"
  | "ineligible"
  | "stale"
  | "busy"
  | "error";

/** Progress copy shown while the desk works through the queue. */
const STATUS_TEXT: Record<string, string> = {
  queued: "Waiting for the newsroom…",
  running: "The Investigation Desk is reading the evidence…",
};

/**
 * Start or join one story's investigation and follow it to its report.
 * The story copy renders from the start reply before any polling begins.
 */
export function InvestigatePage(props: { articleId: string; date: string }) {
  const [phase, setPhase] = createSignal<Phase>("starting");
  const [story, setStory] = createSignal<InvestigationStory | null>(null);
  const [report, setReport] = createSignal<InvestigationReport | null>(null);
  const [reason, setReason] = createSignal<string | null>(null);
  const [error, setError] = createSignal<string | null>(null);
  let startController: AbortController | undefined;
  let pollController: AbortController | undefined;
  let pollTimer: number | undefined;

  function clearPolling(): void {
    if (pollTimer !== undefined) {
      window.clearTimeout(pollTimer);
      pollTimer = undefined;
    }
    pollController?.abort();
    pollController = undefined;
  }

  function schedulePoll(articleId: string, date: string): void {
    window.clearTimeout(pollTimer);
    pollTimer = window.setTimeout(() => {
      pollTimer = undefined;
      void poll(articleId, date);
    }, POLL_INTERVAL_MS);
  }

  async function poll(articleId: string, date: string): Promise<void> {
    pollController?.abort();
    const controller = new AbortController();
    pollController = controller;
    try {
      const payload = await fetchInvestigationStatus(articleId, date, controller.signal);
      if (controller.signal.aborted) return;
      if (payload.status === "complete") {
        setReport(payload.report ?? null);
        setPhase("complete");
        return;
      }
      if (payload.status === "queued" || payload.status === "running") {
        setPhase(payload.status);
        schedulePoll(articleId, date);
        return;
      }
      // `error` keeps the desk's reason; `missing` means the request is no
      // longer tracked (normally only after a restart), which merits a retry.
      setReason(
        payload.reason ??
          (payload.status === "missing"
            ? "The investigation request is no longer queued."
            : "The Investigation Desk could not produce a report."),
      );
      setPhase("error");
    } catch (failure) {
      if (controller.signal.aborted) return;
      setError(errorMessage(failure));
      setPhase("error");
    } finally {
      if (pollController === controller) pollController = undefined;
    }
  }

  async function start(articleId: string, date: string): Promise<void> {
    clearPolling();
    startController?.abort();
    const controller = new AbortController();
    startController = controller;
    setPhase("starting");
    setReason(null);
    setError(null);
    setReport(null);
    try {
      const payload = await startInvestigation(articleId, date, controller.signal);
      if (controller.signal.aborted) return;
      if (payload.story) setStory(payload.story);
      switch (payload.status) {
        case "complete":
          setReport(payload.report ?? null);
          setPhase("complete");
          break;
        case "ineligible":
          setReason(payload.reason ?? null);
          setPhase("ineligible");
          break;
        case "stale":
          setStory(null);
          setReason(payload.reason ?? null);
          setPhase("stale");
          break;
        case "busy":
          setReason(payload.reason ?? null);
          setPhase("busy");
          break;
        case "error":
          setReason(payload.reason ?? null);
          setPhase("error");
          break;
        default:
          setPhase(payload.status);
          schedulePoll(articleId, date);
      }
    } catch (failure) {
      if (controller.signal.aborted) return;
      setError(errorMessage(failure));
      setPhase("error");
    } finally {
      if (startController === controller) startController = undefined;
    }
  }

  // One start per article/date pair; retries reuse the same entry point.
  createEffect(
    () => [props.articleId, props.date] as const,
    ([articleId, date]) => {
      if (!articleId || !date) return;
      void start(articleId, date);
    },
  );

  onCleanup(() => {
    clearPolling();
    startController?.abort();
  });

  return (
    <article class="investigate-page">
      <p class="kicker">
        <a class="investigate-back" href={navHref("/investigations")}>
          Investigation Desk
        </a>
        <Show when={props.date}>
          {" · "}
          <a class="investigate-back" href={navHref(`/archive/${encodeURIComponent(props.date)}`)}>
            Back to edition
          </a>
        </Show>
      </p>

      <Show
        when={props.articleId && props.date}
        fallback={
          <div class="investigate-missing-date">
            <h1 class="page-title">Story not specified.</h1>
            <p class="page-deck">
              Start an investigation from a story headline in a published edition.
            </p>
            <p class="investigate-missing-back">
              <a href={navHref("/archive")}>Browse the archive</a>
              {" · "}
              <a href={navHref("/investigations")}>Investigation Desk</a>
            </p>
          </div>
        }
      >
        <header class="page-intro">
          <p class="kicker">{story()?.section ?? "On-demand investigation"}</p>
          <Show
            when={story()}
            fallback={
              <h1 class="page-title">
                {phase() === "stale" ? "Story no longer in this edition." : "Opening an investigation."}
              </h1>
            }
          >
            {(payload) => (
              <>
                <h1 class="page-title">{payload().headline}</h1>
                <Show when={payload().blurb}>
                  <p class="page-deck">{payload().blurb}</p>
                </Show>
              </>
            )}
          </Show>
        </header>

        <Show when={story()?.image}>
          <figure class="article-figure investigate-figure">
            <img
              src={story()!.image!}
              alt={story()!.image_alt ?? story()!.headline}
              loading="lazy"
              onError={(event) => {
                (event.currentTarget.parentElement as HTMLElement).hidden = true;
              }}
            />
          </figure>
        </Show>

        <Show when={phase() === "starting"}>
          <p class="investigate-loading">Opening the investigation request…</p>
        </Show>

        <Show when={phase() === "queued" || phase() === "running"}>
          <p class="investigate-status" role="status">
            {STATUS_TEXT[phase()] ?? STATUS_TEXT.running}
          </p>
        </Show>

        <Show when={phase() === "ineligible"}>
          <div class="investigate-ineligible">
            <h2 class="investigate-ineligible-title">Not eligible for investigation.</h2>
            <p class="investigate-ineligible-reason">{reason()}</p>
          </div>
        </Show>

        <Show when={phase() === "stale"}>
          <div class="investigate-stale">
            <h2 class="investigate-stale-title">Story no longer in this edition.</h2>
            <p class="investigate-stale-reason">
              {reason() ?? "This story is no longer in the current edition. Reload the front page and try again."}
            </p>
            <p class="investigate-missing-back">
              <a href={navHref("/")}>Front page</a>
              {" · "}
              <a href={navHref("/archive")}>Browse the archive</a>
            </p>
          </div>
        </Show>

        <Show when={phase() === "busy"}>
          <div class="investigate-busy" role="alert">
            <p>{reason() ?? "The Investigation Desk is busy. Try again shortly."}</p>
            <button
              class="investigate-retry"
              onClick={() => void start(props.articleId, props.date)}
            >
              Try again
            </button>
          </div>
        </Show>

        <Show when={phase() === "error"}>
          <div class="investigate-error" role="alert">
            <p>{error() ?? reason() ?? "The investigation could not be started."}</p>
            <button
              class="investigate-retry"
              onClick={() => void start(props.articleId, props.date)}
            >
              Try again
            </button>
          </div>
        </Show>

        <Show when={phase() === "complete" && report()}>
          {(payload) => <InvestigationAnalysis report={payload()} handoffOpen />}
        </Show>
      </Show>
    </article>
  );
}

/** Route wrapper: the story fingerprint comes from the path and the edition date from the query. */
export default function InvestigateRoute() {
  const params = useParams();
  const [search] = useSearchParams();
  return (
    <InvestigatePage
      articleId={params.article_id ?? ""}
      date={typeof search.date === "string" ? search.date : ""}
    />
  );
}
