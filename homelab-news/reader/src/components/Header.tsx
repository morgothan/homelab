import { For } from "solid-js";
import { NAV_ITEMS, SITE_NAME, TAGLINE, navHref } from "../config";

/** "Friday, November 27, 2026" — the edition date line above the masthead. */
function editionDate(now: Date = new Date()): string {
  return now.toLocaleDateString("en-US", {
    weekday: "long",
    year: "numeric",
    month: "long",
    day: "numeric",
  });
}

/** NYT-style masthead: utility line, blackletter title, sticky section nav. */
export default function Header() {
  return (
    <header class="site-header">
      <div class="utility-bar">
        <span class="utility-date">{editionDate()}</span>
        <span class="utility-status">
          <span class="live-dot" aria-hidden="true" />
          Today's Paper
        </span>
      </div>
      <div class="masthead-row">
        <a class="masthead" href={navHref("/")}>
          {SITE_NAME}
        </a>
        <p class="tagline">{TAGLINE}</p>
      </div>
      <nav class="section-nav" aria-label="Sections">
        <ul>
          <For each={NAV_ITEMS}>
            {(item) => (
              <li>
                <a href={navHref(item.path)}>{item.label}</a>
              </li>
            )}
          </For>
        </ul>
      </nav>
    </header>
  );
}
