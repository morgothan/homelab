import { For, Show } from "solid-js";
import type { InvestigationReport } from "../api";
import { navHref } from "../config";

/** "2026-11-27 12:34 UTC", matching the classic investigation rows. */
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

/** One report's full analysis; shared by group accordions and the detail page. */
export default function InvestigationAnalysis(props: {
  report: InvestigationReport;
  link?: boolean;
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
