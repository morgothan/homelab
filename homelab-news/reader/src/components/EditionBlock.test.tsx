import { render } from "@solidjs/web";
import { afterEach, describe, expect, it } from "vitest";
import EditionBlock from "./EditionBlock";
import type { Edition } from "../api";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
});

function mount(edition: Edition, linkArticles?: boolean) {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <EditionBlock edition={edition} linkArticles={linkArticles} />, container);
  return container;
}

const EDITION: Edition = {
  date: "2026-11-27",
  built_at: "2026-11-27T06:00:00+00:00",
  generation_status: "ok",
  lead: {
    headline: "Storm knocks out the east ridge",
    blurb: "Crews expect power back before dawn.",
    section: "Public Safety",
  },
  sections: [
    {
      name: "City Hall",
      articles: [
        {
          headline: "Council approves the fiber plan",
          blurb: "A 6–1 vote ends two years of debate.",
          section: "City Hall",
        },
        {
          headline: "New arrivals",
          blurb: "",
          section: "Arts & Entertainment",
          source: "seerr-library-additions",
          media_additions: ["Movie One (2026)", "Series Two"],
        },
      ],
    },
  ],
  investigations: [],
};

describe("EditionBlock", () => {
  it("renders the date line and story count", () => {
    const container = mount(EDITION);
    expect(container.querySelector(".edition-date")!.textContent).toBe("Friday, November 27, 2026");
    expect(container.querySelector(".edition-count")!.textContent).toBe("3 stories");
  });

  it("renders the lead story", () => {
    const container = mount(EDITION);
    const lead = container.querySelector(".edition-lead")!;
    expect(lead.querySelector(".article-kicker")!.textContent).toBe("Lead Story");
    expect(lead.querySelector(".article-headline")!.textContent).toBe(EDITION.lead!.headline);
    expect(lead.querySelector(".article-blurb")!.textContent).toBe(EDITION.lead!.blurb);
  });

  it("cycles section kickers by article index within a section", () => {
    const container = mount(EDITION);
    const articles = [...container.querySelectorAll(".edition-section .article-card")];
    expect(articles.map((article) => article.querySelector(".article-kicker")!.textContent))
      .toEqual(["Report", "Update"]);
  });

  it("renders section columns with their articles", () => {
    const container = mount(EDITION);
    const sections = [...container.querySelectorAll(".edition-section")];
    expect(sections.map((section) => section.querySelector(".edition-section-name")!.textContent))
      .toEqual(["City Hall"]);
    const headlines = [...sections[0].querySelectorAll(".article-headline")];
    expect(headlines.map((h) => h.textContent)).toEqual([
      "Council approves the fiber plan",
      "New arrivals",
    ]);
  });

  it("renders every headline as plain text when archive links are disabled", () => {
    const container = mount(EDITION, false);
    const headlines = [...container.querySelectorAll(".article-headline")];
    expect(container.querySelectorAll("a.article-headline")).toHaveLength(0);
    expect(headlines.every((headline) => headline.tagName === "SPAN")).toBe(true);
    expect(headlines.map((headline) => headline.textContent)).toEqual([
      EDITION.lead!.headline,
      "Council approves the fiber plan",
      "New arrivals",
    ]);
  });

  it("renders media additions as lists", () => {
    const container = mount(EDITION);
    const items = [...container.querySelectorAll(".article-media li")];
    expect(items.map((li) => li.textContent)).toEqual(["Movie One (2026)", "Series Two"]);
  });

  it("shows a stale badge on a live edition whose generation status is not ok", () => {
    const container = mount({ ...EDITION, live: true, generation_status: "updating" });
    const stale = container.querySelector(".edition-stale");
    expect(stale).not.toBeNull();
    expect(stale!.textContent).toMatch(/stale/i);
    expect(stale!.textContent).toContain("updating");
  });

  it("shows no stale badge on a live healthy edition", () => {
    const container = mount({ ...EDITION, live: true });
    expect(container.querySelector(".edition-stale")).toBeNull();
  });

  it("shows no stale badge on an archived edition regardless of generation status", () => {
    const container = mount({ ...EDITION, generation_status: "updating" });
    expect(container.querySelector(".edition-stale")).toBeNull();
  });

  it("uses semantic article and section elements", () => {
    const container = mount(EDITION);
    expect(container.querySelector("article.edition")).not.toBeNull();
    expect(container.querySelector("section.edition-lead")).not.toBeNull();
    expect(container.querySelector("h2.edition-date")).not.toBeNull();
  });
});
