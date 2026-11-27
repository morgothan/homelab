import { For, Show } from "solid-js";
import type { Edition } from "../api";
import { editionDate } from "../dates";
import ArticleCard from "./ArticleCard";

/** Classic kicker cycles per section (mirrors templates.py). */
const SECTION_KICKERS: Record<string, string[]> = {
  "City Hall": ["Report", "Update", "Bulletin", "Dispatch"],
  "Public Safety": ["Alert", "Incident", "Report", "Advisory"],
  Weather: ["Reading", "Update", "Status", "Monitor"],
  "City Archives": ["Report", "Status", "Update", "Audit"],
  "Arts & Entertainment": ["Review", "Update", "Report", "Feature"],
  "Public Works": ["Update", "Status", "Report", "Notice"],
};
const DEFAULT_KICKERS = ["Report", "Update", "Bulletin", "Notice"];

/** Cycle kickers by article index within its section block. */
function sectionKicker(section: string, index: number): string {
  const cycle = SECTION_KICKERS[section] ?? DEFAULT_KICKERS;
  return cycle[index % cycle.length];
}

/** One dated edition: date rule, lead story, section columns, stale badge. */
export default function EditionBlock(props: { edition: Edition }) {
  const storyCount = () =>
    (props.edition.lead ? 1 : 0) +
    props.edition.sections.reduce((total, section) => total + section.articles.length, 0);
  const stale = () => props.edition.generation_status !== "ok";

  return (
    <article class="edition" aria-labelledby={`edition-${props.edition.date}`}>
      <header class="edition-header">
        <h2 class="edition-date" id={`edition-${props.edition.date}`}>
          {editionDate(props.edition.date)}
        </h2>
        <span class="edition-count">
          {storyCount()} {storyCount() === 1 ? "story" : "stories"}
        </span>
      </header>

      <Show when={stale()}>
        <p class="edition-stale" role="status">
          Stale edition — generation status: {props.edition.generation_status}
        </p>
      </Show>

      <Show when={props.edition.lead}>
        {(lead) => (
          <section class="edition-lead" aria-label="Lead story">
            <ArticleCard article={lead()} date={props.edition.date} variant="lead" heading="h3" kicker="Lead Story" />
          </section>
        )}
      </Show>

      <Show when={props.edition.sections.length > 0}>
        <div class="edition-sections">
          <For each={props.edition.sections}>
            {(section, index) => (
              <section
                class="edition-section"
                aria-labelledby={`section-${props.edition.date}-${index()}`}
              >
                <h3 class="edition-section-name" id={`section-${props.edition.date}-${index()}`}>
                  {section.name}
                </h3>
                <For each={section.articles}>
                  {(article, articleIndex) => (
                    <ArticleCard
                      article={article}
                      date={props.edition.date}
                      variant="column"
                      heading="h4"
                      kicker={sectionKicker(section.name, articleIndex())}
                    />
                  )}
                </For>
              </section>
            )}
          </For>
        </div>
      </Show>
    </article>
  );
}
