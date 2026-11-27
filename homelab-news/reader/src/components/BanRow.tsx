import { For, Show } from "solid-js";
import type { Ban, Intel } from "../api";

/** Ordinal suffix for offense counts, matching the classic page. */
function ordinal(count: number): string {
  const suffixes = ["th", "st", "nd", "rd"];
  const value = count % 100;
  return `${count}${suffixes[(value - 20) % 10] ?? suffixes[value] ?? suffixes[0]}`;
}

/** Regional-indicator flag for an ISO country code, empty when unusable. */
function flagEmoji(code: string): string {
  const upper = code.trim().toUpperCase();
  if (!/^[A-Z]{2}$/.test(upper)) return "";
  return String.fromCodePoint(
    ...[...upper].map((letter) => 0x1f1e6 + letter.charCodeAt(0) - 65),
  );
}

/** One muted line combining everything the intel cache knows about an IP. */
function intelLine(intel: Intel): string {
  const parts: string[] = [];
  const location = [intel.city, intel.country].filter(Boolean).join(", ");
  const place = [intel.country_code ? flagEmoji(intel.country_code) : "", location]
    .filter(Boolean)
    .join(" ");
  if (place) parts.push(place);
  const org = intel.org || intel.isp;
  const orgLine = org && intel.asn ? `${org} (${intel.asn})` : org || intel.asn;
  if (orgLine) parts.push(orgLine);
  if (intel.abuse_score != null) parts.push(`abuse ${Math.round(intel.abuse_score)}%`);
  if (intel.usage_type) parts.push(intel.usage_type);
  if (intel.crowdsec_score != null) parts.push(`CrowdSec ${intel.crowdsec_score}`);
  if (intel.crowdsec_noise != null) parts.push(`noise ${intel.crowdsec_noise}`);
  return parts.join(" · ");
}

export interface BanRowProps {
  ban: Ban;
  intel?: Intel;
  /** Show the fail2ban hit count; CrowdSec rows have none. */
  showHits?: boolean;
}

/** One ban: identity, expiry, offense tier, intel line and probed paths. */
export default function BanRow(props: BanRowProps) {
  const permanent = () => props.ban.expires_in === "permanent";
  const offense = () => props.ban.offense_count ?? 1;
  const tier = () =>
    offense() >= 5 ? "high" : offense() >= 3 ? "medium" : offense() >= 2 ? "low" : null;
  const intel = () => (props.intel ? intelLine(props.intel) : "");

  return (
    <div class="ban-row">
      <div class="ban-line">
        <span class="ban-ip">{props.ban.ip}</span>
        <span class="ban-category">{props.ban.category}</span>
        <Show when={props.showHits}>
          <span class="ban-hits">{`×${props.ban.hit_count}`}</span>
        </Show>
        <span class="ban-blocked">{`+${props.ban.blocked_for}`}</span>
        <span class={`ban-expiry${permanent() ? " ban-expiry--permanent" : ""}`}>
          {permanent() ? "∞ permanent" : `expires in ${props.ban.expires_in}`}
        </span>
        <Show when={tier()}>
          {(level) => (
            <span class={`ban-offense ban-offense--${level()}`}>
              {`⚠ ${ordinal(offense())} offense`}
            </span>
          )}
        </Show>
      </div>
      <Show when={intel()}>
        <p class="ban-intel">{intel()}</p>
      </Show>
      <Show when={props.ban.paths?.length > 0}>
        <ul class="ban-paths">
          <For each={props.ban.paths}>
            {(path) => <li class="ban-path">{path}</li>}
          </For>
        </ul>
      </Show>
    </div>
  );
}
