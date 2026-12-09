import { render } from "@solidjs/web";
import { afterEach, describe, expect, it } from "vitest";
import ArticleCard from "./ArticleCard";
import { navHref } from "../config";
import type { Article } from "../api";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
});

function mount(
  article: Article,
  date = "2026-11-27",
  variant?: "lead" | "column" | "brief",
  kicker?: string,
  linkArticles?: boolean,
) {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(
    () => <ArticleCard article={article} date={date} variant={variant} kicker={kicker}
      linkArticles={linkArticles} />,
    container,
  );
  return container;
}

const ARTICLE: Article = {
  headline: "Council approves the fiber plan",
  blurb: "A 6–1 vote ends two years of debate.",
  section: "City Hall",
};

describe("ArticleCard", () => {

  const IMAGE_ARTICLE: Article = {
    ...ARTICLE,
    image: "/images/posters/abc.jpg",
    image_alt: "Poster: Example Movie (2026)",
  };

  it("renders a story image with its alt text", () => {
    const img = mount(IMAGE_ARTICLE).querySelector(".article-figure img")!;
    expect(img.getAttribute("src")).toBe("/images/posters/abc.jpg");
    expect(img.getAttribute("alt")).toBe("Poster: Example Movie (2026)");
    expect(img.getAttribute("loading")).toBe("lazy");
  });

  it("renders no figure without an image or in a brief", () => {
    expect(mount(ARTICLE).querySelector(".article-figure")).toBeNull();
    dispose?.();
    expect(mount(IMAGE_ARTICLE, "2026-11-27", "brief").querySelector(".article-figure")).toBeNull();
  });

  it("hides the figure when the image fails to load", () => {
    const figure = mount(IMAGE_ARTICLE).querySelector(".article-figure") as HTMLElement;
    figure.querySelector("img")!.dispatchEvent(new Event("error"));
    expect(figure.hidden).toBe(true);
  });
  it("renders the section, headline and blurb", () => {
    const container = mount(ARTICLE);
    expect(container.querySelector(".article-kicker")!.textContent).toBe("City Hall");
    expect(container.querySelector(".article-headline")!.textContent).toBe(ARTICLE.headline);
    expect(container.querySelector(".article-blurb")!.textContent).toBe(ARTICLE.blurb);
  });

  it("prefers an explicit kicker over the article section", () => {
    const container = mount(ARTICLE, "2026-11-27", undefined, "Update");
    expect(container.querySelector(".article-kicker")!.textContent).toBe("Update");
  });

  it("links to the edition's archive day, base-aware", () => {
    const container = mount(ARTICLE, "2026-11-20");
    const link = container.querySelector(".article-headline") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(navHref("/archive/2026-11-20"));
  });

  it("renders headlines as plain text when archive links are disabled", () => {
    const container = mount(ARTICLE, "2026-11-20", undefined, undefined, false);
    const headline = container.querySelector(".article-headline")!;
    expect(headline.tagName).toBe("SPAN");
    expect(headline.textContent).toBe(ARTICLE.headline);
    expect(container.querySelector("a.article-headline")).toBeNull();
  });

  it("links to the matching investigation instead of the archive day", () => {
    const container = mount({ ...ARTICLE, investigation_id: "66a0e71a6e38c27403fb" }, "2026-11-25");
    const link = container.querySelector(".article-headline") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(
      navHref("/investigations/66a0e71a6e38c27403fb"),
    );
  });

  it("still links the investigation when archive links are disabled", () => {
    const container = mount(
      { ...ARTICLE, investigation_id: "abc123" },
      "2026-11-25",
      undefined,
      undefined,
      false,
    );
    const link = container.querySelector(".article-headline") as HTMLAnchorElement;
    expect(link.tagName).toBe("A");
    expect(link.getAttribute("href")).toBe(navHref("/investigations/abc123"));
  });

  it("encodes investigation ids in the href", () => {
    const container = mount({ ...ARTICLE, investigation_id: "a b/c?" }, "2026-11-25");
    const link = container.querySelector(".article-headline") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(navHref("/investigations/a%20b%2Fc%3F"));
  });

  it("links an article id to the on-demand investigation start page", () => {
    const container = mount({ ...ARTICLE, article_id: "0123456789abcdef0123" }, "2026-11-27");
    const link = container.querySelector(".article-headline") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(
      navHref("/investigate/0123456789abcdef0123?date=2026-11-27"),
    );
  });

  it("still links the start page when archive links are disabled", () => {
    const container = mount(
      { ...ARTICLE, article_id: "0123456789abcdef0123" },
      "2026-11-27",
      undefined,
      undefined,
      false,
    );
    const link = container.querySelector(".article-headline") as HTMLAnchorElement;
    expect(link.tagName).toBe("A");
    expect(link.getAttribute("href")).toBe(
      navHref("/investigate/0123456789abcdef0123?date=2026-11-27"),
    );
  });

  it("prefers an investigation report over the start page", () => {
    const container = mount(
      { ...ARTICLE, investigation_id: "abc123", article_id: "0123456789abcdef0123" },
      "2026-11-27",
    );
    const link = container.querySelector(".article-headline") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(navHref("/investigations/abc123"));
  });

  it("encodes article ids and dates in the start href", () => {
    const container = mount({ ...ARTICLE, article_id: "a b/c?" }, "2026-11-27");
    const link = container.querySelector(".article-headline") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe(navHref("/investigate/a%20b%2Fc%3F?date=2026-11-27"));
  });

  it("renders library additions as a list instead of the blurb", () => {
    const container = mount({
      headline: "New arrivals",
      blurb: "Now available: one; two.",
      section: "Arts & Entertainment",
      source: "seerr-library-additions",
      media_additions: ["Movie One (2026)", "Series Two"],
    });
    const items = [...container.querySelectorAll(".article-media li")];
    expect(items.map((li) => li.textContent)).toEqual(["Movie One (2026)", "Series Two"]);
    expect(container.querySelector(".article-blurb")).toBeNull();
  });

  it("renders a compact brief variant", () => {
    const container = mount(ARTICLE, "2026-11-27", "brief");
    expect(container.querySelector(".article-brief")).not.toBeNull();
    expect(container.querySelector(".article-headline")!.textContent).toBe(ARTICLE.headline);
    expect(container.querySelector(".article-brief-blurb")!.textContent).toBe(ARTICLE.blurb);
  });
});
