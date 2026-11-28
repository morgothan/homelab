import { For, Show } from "solid-js";
import type { AsnBlock, AsnSuggestion } from "../api";

export interface AsnPanelsProps {
  suggestions: AsnSuggestion[];
  blocks: AsnBlock[];
}

/** ASN block candidates and the permanently blocked ASN list. */
export default function AsnPanels(props: AsnPanelsProps) {
  return (
    <>
      <Show when={props.suggestions.length > 0}>
        <section class="asn-panel asn-suggestions" aria-labelledby="asn-suggestions-title">
          <header class="asn-panel-head">
            <h2 class="asn-panel-title" id="asn-suggestions-title">
              ASN Block Candidates
            </h2>
            <span class="asn-panel-meta">
              {"manual review — run cf-fail2ban --block-asn <ASN>"}
            </span>
          </header>
          <For each={props.suggestions}>
            {(suggestion) => (
              <div class="asn-row">
                <div class="asn-line">
                  <span class="asn-code">{suggestion.asn}</span>
                  <span class="asn-org">{suggestion.org || "unknown org"}</span>
                </div>
                <span class="asn-meta">
                  {`${suggestion.ip_count} banned IPs · avg abuse ${Math.round(suggestion.avg_abuse)}%`}
                  {suggestion.crowdsec_count
                    ? ` · ${suggestion.crowdsec_count} on CrowdSec blocklist`
                    : ""}
                  {suggestion.usage_type ? ` · ${suggestion.usage_type}` : ""}
                </span>
                <Show when={suggestion.large_asn}>
                  <span class="asn-warning">
                    ⚠ Large shared ASN — block with caution
                  </span>
                </Show>
              </div>
            )}
          </For>
        </section>
      </Show>

      <Show when={props.blocks.length > 0}>
        <section class="asn-panel asn-blocklist" aria-labelledby="asn-blocklist-title">
          <header class="asn-panel-head">
            <h2 class="asn-panel-title" id="asn-blocklist-title">
              ASN Blocklist
            </h2>
            <span class="asn-panel-meta">
              {`${props.blocks.length} ASN${props.blocks.length === 1 ? "" : "s"} permanently blocked`}
              {" · manage with cf-fail2ban --block-asn / --unblock-asn"}
            </span>
          </header>
          <For each={props.blocks}>
            {(block) => (
              <div class="asn-row">
                <div class="asn-line">
                  <span class="asn-code">{block.asn}</span>
                  <span class="asn-org">{block.org || "unknown org"}</span>
                </div>
                <span class="asn-meta">{`blocked ${block.blocked_at} · rule ${block.cf_rule_id}`}</span>
                <Show when={block.notes}>
                  <p class="asn-notes">{block.notes}</p>
                </Show>
              </div>
            )}
          </For>
        </section>
      </Show>
    </>
  );
}
