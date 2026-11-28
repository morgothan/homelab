import { render } from "@solidjs/web";
import { afterEach, describe, expect, it } from "vitest";
import Header from "./Header";
import { navHref, SITE_NAME } from "../config";
import { readFileSync } from "node:fs";

// The nav contract shared with the classic HTML pages; every entry must be a
// base-aware internal link so the same component works at /reader/ and later at /.
const NAV = [
  ["Front Page", "/"],
  ["Current Events", "/current"],
  ["Wire", "/wire"],
  ["Blotter", "/blotter"],
  ["Arts & Entertainment", "/entertainment"],
  ["Archive", "/archive"],
  ["Investigations", "/investigations"],
  ["Trends", "/trends"],
  ["Search", "/search"],
  ["Services", "/services"],
];

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
});

function mount() {
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <Header />, container);
  return container;
}

describe("Header", () => {
  it("renders the exact masthead name", () => {
    const container = mount();
    const masthead = container.querySelector(".masthead");
    expect(masthead).not.toBeNull();
    expect(masthead!.textContent).toBe("The Sketchy As Fuckistan Times");
    expect(SITE_NAME).toBe("The Sketchy As Fuckistan Times");
  });

  it("renders every nav section as a base-aware href", () => {
    const container = mount();
    const links = [...container.querySelectorAll(".section-nav a")] as HTMLAnchorElement[];
    expect(links.map((a) => [a.textContent, a.getAttribute("href")])).toEqual(
      NAV.map(([label, path]) => [label, navHref(path)]),
    );
  });

  it("is base-aware for the /reader/ preview mount", () => {
    expect(navHref("/", "/reader/")).toBe("/reader/");
    expect(navHref("/archive", "/reader/")).toBe("/reader/archive");
    expect(navHref("/", "/")).toBe("/");
  });

  it("styles the router's active link via aria-current", () => {
    const stylesheet = readFileSync("src/styles.css", "utf8");
    expect(stylesheet).toMatch(/a\[aria-current="page"\]/);
  });
});
