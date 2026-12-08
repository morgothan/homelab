import { createEffect, createSignal, For, onCleanup, Show, untrack } from "solid-js";
import { errorMessage, fetchBlotter, type Ban, type Intel } from "../api";
import { createLiveResource } from "../live";
import BanRow from "../components/BanRow";
import AsnPanels from "../components/AsnPanels";
import Sentinel from "../components/Sentinel";

/** The blotter refreshes on the server's 60 s cache cadence. */
const REFRESH_INTERVAL_MS = 60_000;

/** CrowdSec rows fetched per sentinel page. */
const CS_PAGE_SIZE = 50;

/** Same IP twice would render two rows, so pages are deduped on append. */
function dedupeBans(rows: Ban[]): Ban[] {
  const seen = new Set<string>();
  return rows.filter((row) => {
    if (seen.has(row.ip)) return false;
    seen.add(row.ip);
    return true;
  });
}

/** Police Blotter: cf-fail2ban bans, paged CrowdSec bans, and ASN panels. */
export default function BlotterPage() {
  const blotter = createLiveResource(
    (signal) => fetchBlotter(0, CS_PAGE_SIZE, signal),
    { intervalMs: REFRESH_INTERVAL_MS },
  );

  const [csRows, setCsRows] = createSignal<Ban[]>([]);
  const [csTotal, setCsTotal] = createSignal<number | null>(null);
  const [csOffset, setCsOffset] = createSignal(0);
  const [csLoading, setCsLoading] = createSignal(false);
  const [csError, setCsError] = createSignal<string | null>(null);
  const [intel, setIntel] = createSignal<Record<string, Intel>>({});
  const [csOpen, setCsOpen] = createSignal(false);
  let inFlight: AbortController | undefined;

  /** First load and every total change resync page one; same-total polls keep loaded rows. */
  createEffect(
    () => blotter.data(),
    (payload) => {
      if (!payload) return;
      if (untrack(csTotal) !== payload.cs_total) {
        // A sentinel page for the old total must not land after this reset.
        inFlight?.abort();
        setCsTotal(payload.cs_total);
        setCsRows(dedupeBans(payload.cs));
        setCsOffset(payload.cs.length);
        setIntel(payload.intel);
        setCsError(null);
      } else {
        // Fresh intel for page-one IPs, while keeping rows loaded by the sentinel.
        setIntel((known) => ({ ...known, ...payload.intel }));
      }
    },
  );

  async function loadMore(): Promise<void> {
    if (csLoading()) return;
    const offset = csOffset();
    const total = csTotal() ?? 0;
    if (offset >= total) return;
    const controller = new AbortController();
    inFlight = controller;
    setCsLoading(true);
    try {
      const page = await fetchBlotter(offset, CS_PAGE_SIZE, controller.signal);
      if (controller.signal.aborted) return;
      setCsTotal(page.cs_total);
      setCsRows((rows) => dedupeBans([...rows, ...page.cs]));
      setCsOffset(page.cs.length > 0 ? offset + page.cs.length : page.cs_total);
      setIntel((known) => ({ ...known, ...page.intel }));
      setCsError(null);
    } catch (failure) {
      if (!controller.signal.aborted) setCsError(errorMessage(failure));
    } finally {
      if (inFlight === controller) inFlight = undefined;
      setCsLoading(false);
    }
  }

  onCleanup(() => inFlight?.abort());

  const activeCs = () => csTotal() ?? 0;

  return (
    <article class="blotter-page">
      <header class="page-intro">
        <p class="kicker">Police Blotter</p>
        <h1 class="page-title">Police Blotter.</h1>
        <p class="page-deck">
          Active firewall bans from cf-fail2ban and CrowdSec, with ASN block candidates
          for manual review.
        </p>
      </header>

      <Show when={blotter.error()}>
        {(error) => (
          <div class="blotter-error" role="alert">
            <p>Could not load the blotter: {error()}</p>
            <button class="blotter-retry" onClick={() => void blotter.refresh()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={blotter.loading() && blotter.data() === null}>
        <p class="blotter-loading">Loading blotter…</p>
      </Show>

      <Show when={blotter.data()}>
        {(payload) => (
          <>
            <p class="blotter-summary">
              {`${payload().cf.length + payload().cs_total} active ` +
                `ban${payload().cf.length + payload().cs_total === 1 ? "" : "s"} · ` +
                `${payload().cf.length} cf-fail2ban · ${payload().cs_total} CrowdSec`}
            </p>

            <section class="blotter-section blotter-cf" aria-labelledby="blotter-cf-title">
              <header class="blotter-section-head">
                <h2 class="blotter-section-title" id="blotter-cf-title">
                  cf-fail2ban Bans
                </h2>
                <span class="blotter-section-meta">{`${payload().cf.length} active · 24h`}</span>
              </header>
              <Show
                when={payload().cf.length > 0}
                fallback={<p class="blotter-empty">✓ No active cf-fail2ban bans.</p>}
              >
                <For each={payload().cf}>
                  {(ban) => (
                    <BanRow ban={ban} intel={intel()[ban.ip]} showHits />
                  )}
                </For>
              </Show>
            </section>

            <section class="blotter-section blotter-cs" aria-labelledby="blotter-cs-title">
              <header class="blotter-section-head blotter-cs-head">
                <h2 class="blotter-section-title" id="blotter-cs-title">
                  CrowdSec Bans
                </h2>
                <Show when={activeCs() > 0}>
                  <button
                    type="button"
                    class="blotter-cs-toggle"
                    aria-expanded={csOpen() ? "true" : "false"}
                    aria-controls="blotter-cs-body"
                    onClick={() => setCsOpen((open) => !open)}
                  >
                    <span class="blotter-section-meta">{`${activeCs()} active · 4h`}</span>
                    <span class="blotter-cs-toggle-action">
                      {csOpen() ? "Hide list" : "Show list"}
                    </span>
                  </button>
                </Show>
              </header>
              <Show
                when={activeCs() > 0}
                fallback={<p class="blotter-empty">✓ No active CrowdSec bans.</p>}
              >
                <Show when={csOpen()}>
                  <div class="blotter-cs-scroll" id="blotter-cs-body">
                    <For each={csRows()}>
                      {(ban) => <BanRow ban={ban} intel={intel()[ban.ip]} />}
                    </For>
                    <Show when={csError()}>
                      {(message) => (
                        <div class="blotter-cs-error" role="alert">
                          <p>{`Could not load more CrowdSec bans: ${message()}`}</p>
                          <button class="blotter-retry" onClick={() => void loadMore()}>
                            Try again
                          </button>
                        </div>
                      )}
                    </Show>
                    <Show when={csError() === null && csOffset() < activeCs()}>
                      <Sentinel
                        onVisible={() => void loadMore()}
                        disabled={() => csLoading() || csError() !== null}
                        label="Loading more CrowdSec bans…"
                      />
                    </Show>
                  </div>
                </Show>
              </Show>
            </section>

            <AsnPanels
              suggestions={payload().asn_suggestions}
              blocks={payload().asn_blocks}
            />
          </>
        )}
      </Show>
    </article>
  );
}
