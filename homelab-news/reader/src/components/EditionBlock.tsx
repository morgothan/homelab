import { Show } from "solid-js";
import type { Edition } from "../api";
import { editionDate } from "../dates";
import StoryLayout from "./StoryLayout";

/** One dated edition: date rule, lead story, section columns, stale badge. */
export default function EditionBlock(props: { edition: Edition; linkArticles?: boolean }) {
  const storyCount = () =>
    (props.edition.lead ? 1 : 0) +
    props.edition.sections.reduce((total, section) => total + section.articles.length, 0);
  const stale = () => props.edition.live === true && props.edition.generation_status !== "ok";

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

      <StoryLayout
        date={props.edition.date}
        lead={props.edition.lead}
        sections={props.edition.sections}
        linkArticles={props.linkArticles}
        idPrefix={`section-${props.edition.date}`}
      />
    </article>
  );
}
