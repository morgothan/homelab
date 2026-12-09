import { Show } from "solid-js";
import type { Article } from "../api";
import { navHref } from "../config";

export interface ArticleCardProps {
  article: Article;
  /** Edition date; articles link to that day's archive view by default. */
  date: string;
  variant?: "lead" | "column" | "brief";
  /** Heading level for the linked headline; lead stories sit at h3. */
  heading?: "h3" | "h4";
  /** Kicker label; falls back to the article's section. */
  kicker?: string;
  /** Set false to render headlines as plain text (e.g. the rolling edition). */
  linkArticles?: boolean;
}

/** One story block: section kicker, linked headline, deck or library additions. */
export default function ArticleCard(props: ArticleCardProps) {
  /** Investigation and start links outrank the archive day and survive disabled archive links. */
  const href = (): string | null => {
    if (props.article.investigation_id) {
      return navHref(`/investigations/${encodeURIComponent(props.article.investigation_id)}`);
    }
    if (props.article.article_id) {
      return navHref(
        `/investigate/${encodeURIComponent(props.article.article_id)}?date=${encodeURIComponent(props.date)}`,
      );
    }
    return props.linkArticles === false ? null : navHref(`/archive/${props.date}`);
  };
  const additions = () =>
    props.article.source === "seerr-library-additions" &&
    Array.isArray(props.article.media_additions) &&
    props.article.media_additions.length > 0
      ? props.article.media_additions
      : [];
  const headline = () => (
    <Show
      when={href()}
      fallback={<span class="article-headline">{props.article.headline}</span>}
    >
      <a class="article-headline" href={href()!}>
        {props.article.headline}
      </a>
    </Show>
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
          <Show when={props.article.image}>
            <figure class="article-figure">
              <img src={props.article.image} alt={props.article.image_alt ?? ""} loading="lazy"
                onError={(event) => { (event.currentTarget.parentElement as HTMLElement).hidden = true; }} />
            </figure>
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
        {headline()}
        <Show when={props.article.blurb}>
          {" — "}
          <span class="article-brief-blurb">{props.article.blurb}</span>
        </Show>
      </p>
    </Show>
  );
}
