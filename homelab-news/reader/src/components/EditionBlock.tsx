import { For, Show } from "solid-js";
import type { Edition } from "../api";
import ArticleCard from "./ArticleCard";

/** "Friday, November 27, 2026", parsed in UTC so the date never shifts. */
function editionDate(value: string): string {
  const [year, month, day] = value.split("-").map(Number);
  if (!year || !month || !day) return value;
  return new Date(Date.UTC(year, month - 1, day)).toLocaleDateString("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
    year: "numeric",
    timeZone: "UTC",
  });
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
            <ArticleCard article={lead()} date={props.edition.date} variant="lead" heading="h3" />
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
                  {(article) => (
                    <ArticleCard article={article} date={props.edition.date} variant="column" heading="h4" />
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
