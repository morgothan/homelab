/** Publication identity and mount-aware link helpers shared by every view. */

/** Masthead name; matches the classic HTML pages' `config.SITE_NAME`. */
export const SITE_NAME = "The Sketchy As Fuckistan Times";

/** Tagline under the masthead. */
export const TAGLINE = "Homelab Intelligence Dispatch — Est. 2026";

/** API base, independent of where the client is mounted. */
export const API_BASE = "/api/reader";

/** Vite `base` ("/" in dev/tests, "/reader/" in the preview Docker build). */
export const BASE = import.meta.env.BASE_URL;

/**
 * Join PATH onto BASE so internal links work under any mount path.
 * `navHref("/")` is the mount root itself; `navHref("/archive")` gains one slash.
 */
export function navHref(path: string, base: string = BASE): string {
  const root = base.replace(/\/$/, "");
  const tail = path.replace(/^\//, "");
  return tail ? `${root}/${tail}` : `${root}/`;
}

/** Ordered primary nav; labels match the classic HTML nav bar. */
export const NAV_ITEMS = [
  { label: "Front Page", path: "/" },
  { label: "Current Events", path: "/current" },
  { label: "Wire", path: "/wire" },
  { label: "Blotter", path: "/blotter" },
  { label: "Arts & Entertainment", path: "/entertainment" },
  { label: "Archive", path: "/archive" },
  { label: "Investigations", path: "/investigations" },
  { label: "Trends", path: "/trends" },
  { label: "Search", path: "/search" },
  { label: "Services", path: "/services" },
] as const;
