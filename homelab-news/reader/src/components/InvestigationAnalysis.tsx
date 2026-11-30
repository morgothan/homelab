import { createSignal, For, onCleanup, Show } from "solid-js";
import { fetchInvestigation, type InvestigationReport } from "../api";
import { navHref } from "../config";

/** "2026-11-27 12:34 UTC", as shown on investigation rows. */
function investigatedLabel(investigatedAt: string): string {
  return investigatedAt ? `${investigatedAt.slice(0, 16).replace("T", " ")} UTC` : "";
}

/** Status, confidence, and filing time for one report. */
function reportMeta(report: InvestigationReport): string {
  const parts = [
    report.status || "",
    report.confidence ? `${report.confidence} confidence` : "",
    investigatedLabel(report.investigated_at),
  ].filter(Boolean);
  return parts.join(" · ");
}

function ReportSection(props: { label: string; text: string }) {
  return (
    <Show when={props.text}>
      <div class="investigation-report-section">
        <h3 class="investigation-report-label">{props.label}</h3>
        <p class="investigation-report-text">{props.text}</p>
      </div>
    </Show>
  );
}

function ReportListSection(props: { label: string; items: string[] }) {
  return (
    <Show when={props.items.length > 0}>
      <div class="investigation-report-section">
        <h3 class="investigation-report-label">{props.label}</h3>
        <ul class="investigation-report-list">
          <For each={props.items}>
            {(item) => <li class="investigation-report-item">{item}</li>}
          </For>
        </ul>
      </div>
    </Show>
  );
}

/** Copy-paste brief for a deeper investigation, with clipboard affordance. */
function HandoffSection(props: { reportId: string; prompt?: string; open?: boolean }) {
  const [visible, setVisible] = createSignal(props.open === true);
  const [status, setStatus] = createSignal("");
  const [loading, setLoading] = createSignal(false);
  const [loaded, setLoaded] = createSignal<string | null>(null);
  let promptNode: HTMLPreElement | undefined;
  let resetTimer: number | undefined;
  let flight: AbortController | undefined;

  onCleanup(() => {
    window.clearTimeout(resetTimer);
    flight?.abort();
  });

  function announce(message: string): void {
    setStatus(message);
    window.clearTimeout(resetTimer);
    resetTimer = window.setTimeout(() => setStatus(""), 2500);
  }

  async function ensurePrompt(): Promise<string | null> {
    if (props.prompt) return props.prompt;
    const known = loaded();
    if (known !== null) return known;
    flight?.abort();
    const controller = new AbortController();
    flight = controller;
    setLoading(true);
    try {
      const payload = await fetchInvestigation(props.reportId, controller.signal);
      if (controller.signal.aborted) return null;
      const fetched = payload.report.handoff_prompt ?? "";
      setLoaded(fetched);
      return fetched || null;
    } catch {
      if (!controller.signal.aborted) setStatus("Could not load the prompt.");
      return null;
    } finally {
      if (flight === controller) flight = undefined;
      setLoading(false);
    }
  }

  async function reveal(): Promise<void> {
    if (visible()) {
      setVisible(false);
      return;
    }
    // Group payloads omit the prompt to stay bounded, so a list view loads it
    // from the report's detail endpoint on first use.
    if (props.prompt || loaded() || await ensurePrompt()) {
      setStatus("");
      setVisible(true);
    }
  }

  async function copy(): Promise<void> {
    const text = props.prompt || loaded() || await ensurePrompt();
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      announce("Copied");
    } catch {
      // Clipboard access is unavailable (for example on plain HTTP): reveal the
      // prompt and select it so the reader can copy it manually.
      setVisible(true);
      if (promptNode) {
        const range = document.createRange();
        range.selectNodeContents(promptNode);
        const selection = window.getSelection();
        selection?.removeAllRanges();
        selection?.addRange(range);
      }
      announce("Select the prompt and press Ctrl+C");
    }
  }

  return (
    <section class="investigation-handoff">
      <h3 class="investigation-handoff-title">For a more detailed analysis/fix</h3>
      <p class="investigation-handoff-note">
        Copy this prompt into the agent of your choice. It asks for a read-only
        investigation and a proposed fix; nothing changes until you approve it.
      </p>
      <div class="investigation-handoff-actions">
        <button type="button" class="investigation-handoff-copy" onClick={() => void copy()}>
          Copy prompt
        </button>
        <button
          type="button"
          class="investigation-handoff-toggle"
          onClick={() => void reveal()}
        >
          {visible() ? "Hide prompt" : "Show prompt"}
        </button>
        <span class="investigation-handoff-status" role="status" aria-live="polite">
          {loading() ? "Loading prompt…" : status()}
        </span>
      </div>
      <pre
        class="investigation-handoff-prompt"
        ref={(element) => { promptNode = element; }}
        hidden={!visible()}
      >
        {props.prompt || loaded() || ""}
      </pre>
    </section>
  );
}

/** One report's full analysis; shared by group accordions and the detail page. */
export default function InvestigationAnalysis(props: {
  report: InvestigationReport;
  link?: boolean;
  /** Open the handoff prompt immediately on full report pages. */
  handoffOpen?: boolean;
}) {
  return (
    <article class="investigation-report">
      <h2 class="investigation-report-headline">{props.report.headline}</h2>
      <p class="investigation-report-meta">{reportMeta(props.report)}</p>
      <ReportSection label="Finding" text={props.report.finding} />
      <ReportSection label="Impact" text={props.report.impact} />
      <ReportSection label="Triage reason" text={props.report.triage_reason} />
      <ReportListSection label="Evidence" items={props.report.evidence} />
      <ReportListSection label="Alternatives" items={props.report.alternatives} />
      <ReportListSection label="Next checks" items={props.report.next_checks} />
      <ReportSection label="Limitations" text={props.report.limitations} />
      <HandoffSection
        reportId={props.report.id}
        prompt={props.report.handoff_prompt}
        open={props.handoffOpen}
      />
      <Show when={props.link !== false}>
        <p class="investigation-report-detail">
          <a
            class="investigation-report-link"
            href={navHref(`/investigations/${encodeURIComponent(props.report.id)}`)}
          >
            Full report
          </a>
        </p>
      </Show>
    </article>
  );
}
