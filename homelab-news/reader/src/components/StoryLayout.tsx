import { For, Show } from "solid-js";
import type { Article, Section } from "../api";
import { sectionKicker } from "../kickers";
import ArticleCard from "./ArticleCard";

export interface StoryLayoutProps {
  /** Edition date used for archive links; ignored when linkArticles is false. */
  date: string;
  lead?: Article | null;
  sections: Section[];
  linkArticles?: boolean;
  /** Prefix for section heading ids; each section appends its index. */
  idPrefix: string;
}

/** Lead story plus section columns, shared by dated editions and the wire page. */
export default function StoryLayout(props: StoryLayoutProps) {
  return (
    <>
      <Show when={props.lead}>
        {(lead) => (
          <section class="edition-lead" aria-label="Lead story">
            <ArticleCard
              article={lead()}
              date={props.date}
              variant="lead"
              heading="h3"
              kicker="Lead Story"
              linkArticles={props.linkArticles}
            />
          </section>
        )}
      </Show>

      <Show when={props.sections.length > 0}>
        <div class="edition-sections">
          <For each={props.sections}>
            {(section, index) => (
              <section
                class="edition-section"
                aria-labelledby={`${props.idPrefix}-${index()}`}
              >
                <h3 class="edition-section-name" id={`${props.idPrefix}-${index()}`}>
                  {section.name}
                </h3>
                <For each={section.articles}>
                  {(article, articleIndex) => (
                    <ArticleCard
                      article={article}
                      date={props.date}
                      variant="column"
                      heading="h4"
                      kicker={sectionKicker(section.name, articleIndex())}
                      linkArticles={props.linkArticles}
                    />
                  )}
                </For>
              </section>
            )}
          </For>
        </div>
      </Show>
    </>
  );
}
