import { Show } from "solid-js";
import type { Article } from "../api";
import { navHref } from "../config";

export interface ArticleCardProps {
  article: Article;
  /** Edition date; every article links to that day's archive view. */
  date: string;
  variant?: "lead" | "column" | "brief";
  /** Heading level for the linked headline; lead stories sit at h3. */
  heading?: "h3" | "h4";
  /** Kicker label; falls back to the article's section. */
  kicker?: string;
}

/** One story block: section kicker, linked headline, deck or library additions. */
export default function ArticleCard(props: ArticleCardProps) {
  const href = () => navHref(`/archive/${props.date}`);
  const additions = () =>
    props.article.source === "seerr-library-additions" &&
    Array.isArray(props.article.media_additions) &&
    props.article.media_additions.length > 0
      ? props.article.media_additions
      : [];
  const headline = () => (
    <a class="article-headline" href={href()}>
      {props.article.headline}
    </a>
  );

  return (
    <Show
      when={props.variant === "brief"}
      fallback={
        <article class={`article-card article-card--${props.variant ?? "column"}`}>
          <p class="article-kicker">{props.kicker ?? props.article.section}</p>
          <Show when={props.heading !== "h4"} fallback={<h4>{headline()}</h4>}>
            <h3>{headline()}</h3>
          </Show>
          <Show
            when={additions().length > 0}
            fallback={<Show when={props.article.blurb}><p class="article-blurb">{props.article.blurb}</p></Show>}
          >
            <p class="article-media-label">Now available:</p>
            <ul class="article-media">
              {additions().map((item) => (
                <li>{item}</li>
              ))}
            </ul>
          </Show>
        </article>
      }
    >
      <p class="article-brief">
        <a class="article-headline" href={href()}>
          {props.article.headline}
        </a>
        <Show when={props.article.blurb}>
          {" — "}
          <span class="article-brief-blurb">{props.article.blurb}</span>
        </Show>
      </p>
    </Show>
  );
}
