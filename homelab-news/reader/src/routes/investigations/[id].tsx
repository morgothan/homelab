import { createEffect, createSignal, onCleanup, Show } from "solid-js";
import { useParams } from "@solidjs/router";
import { errorMessage, fetchInvestigation, ReaderApiError, type InvestigationReport } from "../../api";
import { navHref } from "../../config";
import InvestigationAnalysis from "../../components/InvestigationAnalysis";

/** Unknown report ids are a missing page, not an error. */
function isMissing(error: unknown): boolean {
  return error instanceof ReaderApiError && (error.status === 404 || error.status === 400);
}

/** Direct-link detail route for one report. */
export function InvestigationDetail(props: { id: string }) {
  const [report, setReport] = createSignal<InvestigationReport | null>(null);
  const [loading, setLoading] = createSignal(true);
  const [missing, setMissing] = createSignal<string | null>(null);
  const [error, setError] = createSignal<string | null>(null);
  let inFlight: AbortController | undefined;

  async function load(): Promise<void> {
    inFlight?.abort();
    const controller = new AbortController();
    inFlight = controller;
    setLoading(true);
    setError(null);
    try {
      const payload = await fetchInvestigation(props.id, controller.signal);
      if (controller.signal.aborted) return;
      setReport(payload.report);
      setMissing(null);
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (isMissing(failure)) {
        setReport(null);
        setMissing(props.id);
      } else {
        setError(errorMessage(failure));
      }
    } finally {
      if (inFlight === controller) inFlight = undefined;
      setLoading(false);
    }
  }

  // An id change resets the page and cancels the request for the old report.
  createEffect(
    () => props.id,
    () => {
      setReport(null);
      setMissing(null);
      void load();
    },
  );

  onCleanup(() => inFlight?.abort());

  return (
    <article class="investigation-detail-page">
      <p class="kicker">
        <a class="investigation-detail-back" href={navHref("/investigations")}>
          Investigations
        </a>
      </p>

      <Show when={missing()}>
        {(id) => (
          <div class="investigation-missing">
            <h1 class="page-title">Investigation not found.</h1>
            <p class="page-deck">{`No archived report matches ${id()}.`}</p>
            <p class="investigation-missing-back">
              <a href={navHref("/investigations")}>Back to investigations</a>
            </p>
          </div>
        )}
      </Show>

      <Show when={error()}>
        {(message) => (
          <div class="investigation-detail-error" role="alert">
            <p>{`Could not load the report: ${message()}`}</p>
            <button class="investigations-retry" onClick={() => void load()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={loading() && report() === null && missing() === null}>
        <p class="investigations-loading">Loading the report…</p>
      </Show>

      <Show when={report()}>
        {(payload) => (
          <>
            <header class="page-intro">
              <p class="kicker">Investigation report</p>
              <h1 class="page-title">Filed findings.</h1>
            </header>
            <InvestigationAnalysis report={payload()} link={false} handoffOpen />
          </>
        )}
      </Show>
    </article>
  );
}

/** Route wrapper: the report id comes from the filesystem route. */
export default function InvestigationDetailRoute() {
  const params = useParams();
  return <InvestigationDetail id={params.id ?? ""} />;
}
