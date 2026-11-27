import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, describe, expect, it } from "vitest";
import AsnPanels from "./AsnPanels";
import type { AsnBlock, AsnSuggestion } from "../api";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
});

function mount(props: { suggestions: AsnSuggestion[]; blocks: AsnBlock[] }) {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <AsnPanels {...props} />, container);
  flush();
  return container;
}

const SUGGESTIONS: AsnSuggestion[] = [
  {
    asn: "AS64500",
    org: "Acme Hosting",
    ip_count: 4,
    avg_abuse: 100,
    usage_type: "Data Center/Web Hosting",
    crowdsec_count: 3,
    ips: ["203.0.113.10", "203.0.113.11"],
    large_asn: false,
  },
  {
    asn: "AS64501",
    org: "Mega Cloud",
    ip_count: 12,
    avg_abuse: 74.5,
    usage_type: "Content Delivery Network",
    crowdsec_count: 0,
    ips: [],
    large_asn: true,
  },
];

const BLOCKS: AsnBlock[] = [
  {
    asn: "AS64502",
    org: "Spam Farm",
    blocked_at: "2026-11-20",
    cf_rule_id: "rule-42",
    notes: "Repeat scanner source; unblock after 30 days.",
  },
];

describe("AsnPanels", () => {
  it("renders block candidates with counts, abuse, usage type and CrowdSec count", () => {
    const container = mount({ suggestions: SUGGESTIONS, blocks: [] });

    const panel = container.querySelector(".asn-suggestions")!;
    expect(panel.querySelector(".asn-panel-title")!.textContent).toBe("ASN Block Candidates");
    expect(panel.querySelector(".asn-panel-meta")!.textContent)
      .toBe("manual review — run cf-fail2ban --block-asn <ASN>");

    const rows = [...panel.querySelectorAll(".asn-row")];
    expect(rows).toHaveLength(2);
    expect(rows[0].querySelector(".asn-code")!.textContent).toBe("AS64500");
    expect(rows[0].querySelector(".asn-org")!.textContent).toBe("Acme Hosting");
    expect(rows[0].querySelector(".asn-meta")!.textContent)
      .toBe("4 banned IPs · avg abuse 100% · 3 on CrowdSec blocklist · Data Center/Web Hosting");
    expect(rows[0].querySelector(".asn-warning")).toBeNull();

    expect(rows[1].querySelector(".asn-meta")!.textContent)
      .toBe("12 banned IPs · avg abuse 75% · Content Delivery Network");
    expect(rows[1].querySelector(".asn-warning")!.textContent)
      .toBe("⚠ Large shared ASN — block with caution");
  });

  it("renders the permanent blocklist with rule, timestamp and notes", () => {
    const container = mount({ suggestions: [], blocks: BLOCKS });

    expect(container.querySelector(".asn-suggestions")).toBeNull();
    const panel = container.querySelector(".asn-blocklist")!;
    expect(panel.querySelector(".asn-panel-title")!.textContent).toBe("ASN Blocklist");
    expect(panel.querySelector(".asn-panel-meta")!.textContent)
      .toBe("1 ASN permanently blocked · manage with cf-fail2ban --block-asn / --unblock-asn");

    const row = panel.querySelector(".asn-row")!;
    expect(row.querySelector(".asn-code")!.textContent).toBe("AS64502");
    expect(row.querySelector(".asn-org")!.textContent).toBe("Spam Farm");
    expect(row.querySelector(".asn-meta")!.textContent)
      .toBe("blocked 2026-11-20 · rule rule-42");
    expect(row.querySelector(".asn-notes")!.textContent)
      .toBe("Repeat scanner source; unblock after 30 days.");
  });

  it("renders nothing when both lists are empty", () => {
    const container = mount({ suggestions: [], blocks: [] });
    expect(container.textContent!.trim()).toBe("");
  });
});
