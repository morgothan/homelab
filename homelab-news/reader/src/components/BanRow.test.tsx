import { flush } from "solid-js";
import { render } from "@solidjs/web";
import { afterEach, describe, expect, it } from "vitest";
import BanRow from "./BanRow";
import type { Ban, Intel } from "../api";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
});

function mount(props: { ban: Ban; intel?: Intel; showHits?: boolean }) {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <BanRow {...props} />, container);
  flush();
  return container;
}

const BAN: Ban = {
  ip: "203.0.113.10",
  banned_since: "2026-11-27T09:00:00+00:00",
  expires_at: "2026-11-28T09:00:00+00:00",
  blocked_for: "24h",
  expires_in: "20h 45m",
  hit_count: 7,
  paths: ["/.env", "/wp-login.php"],
  category: "vulnerability scan",
  offense_count: 1,
};

const INTEL: Intel = {
  country_code: "US",
  country: "United States",
  city: "Ashburn",
  org: "Acme Hosting",
  asn: "AS64500",
  abuse_score: 100,
  usage_type: "Data Center/Web Hosting",
  crowdsec_score: 4.5,
  crowdsec_noise: 2,
};

describe("BanRow", () => {
  it("renders ip, category, hit count, blocked duration, expiry, intel and paths", () => {
    const container = mount({ ban: BAN, intel: INTEL, showHits: true });

    expect(container.querySelector(".ban-ip")!.textContent).toBe("203.0.113.10");
    expect(container.querySelector(".ban-category")!.textContent).toBe("vulnerability scan");
    expect(container.querySelector(".ban-hits")!.textContent).toBe("×7");
    expect(container.querySelector(".ban-blocked")!.textContent).toBe("+24h");
    expect(container.querySelector(".ban-expiry")!.textContent).toBe("expires in 20h 45m");
    expect(container.querySelector(".ban-expiry")!.classList.contains("ban-expiry--permanent"))
      .toBe(false);

    expect(container.querySelector(".ban-intel")!.textContent).toBe(
      "🇺🇸 Ashburn, United States · Acme Hosting (AS64500) · abuse 100% · " +
        "Data Center/Web Hosting · CrowdSec 4.5 · noise 2",
    );

    const paths = [...container.querySelectorAll(".ban-path")].map((node) => node.textContent);
    expect(paths).toEqual(["/.env", "/wp-login.php"]);
  });

  it("renders permanent bans with the infinity mark", () => {
    const container = mount({ ban: { ...BAN, expires_in: "permanent" }, showHits: true });

    const expiry = container.querySelector(".ban-expiry")!;
    expect(expiry.textContent).toBe("∞ permanent");
    expect(expiry.classList.contains("ban-expiry--permanent")).toBe(true);
  });

  it("renders offense badges in tiers", () => {
    const tiers: [number, string, string][] = [
      [5, "ban-offense--high", "⚠ 5th offense"],
      [4, "ban-offense--medium", "⚠ 4th offense"],
      [3, "ban-offense--medium", "⚠ 3rd offense"],
      [2, "ban-offense--low", "⚠ 2nd offense"],
    ];
    for (const [count, modifier, text] of tiers) {
      dispose?.();
      dispose = undefined;
      document.body.innerHTML = "";
      const container = mount({ ban: { ...BAN, offense_count: count } });
      const badge = container.querySelector(".ban-offense")!;
      expect(badge.textContent).toBe(text);
      expect(badge.classList.contains(modifier)).toBe(true);
    }
  });

  it("omits the offense badge for a first offense", () => {
    const container = mount({ ban: { ...BAN, offense_count: 1 } });
    expect(container.querySelector(".ban-offense")).toBeNull();
  });

  it("omits hits for CrowdSec rows and renders nothing without intel", () => {
    const container = mount({ ban: { ...BAN, hit_count: 0 } });

    expect(container.querySelector(".ban-hits")).toBeNull();
    expect(container.querySelector(".ban-intel")).toBeNull();
    expect(container.querySelector(".ban-paths")).not.toBeNull();
  });

  it("renders no paths block when the paths list is empty", () => {
    const container = mount({ ban: { ...BAN, paths: [] } });
    expect(container.querySelector(".ban-paths")).toBeNull();
  });
});
