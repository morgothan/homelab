/** Typed access to the read-only reader API served at /api/reader. */

import { API_BASE } from "./config";

export interface ReaderMeta {
  site_name: string;
  sections: string[];
}

export interface Article {
  headline: string;
  blurb: string;
  section: string;
  source?: string;
  media_additions?: string[];
}

export interface Section {
  name: string;
  articles: Article[];
}

export interface InvestigationSummary {
  id: string;
  headline: string;
  investigated_at: string;
  confidence: string;
  status: string;
}

export interface Edition {
  date: string;
  built_at: string | null;
  generation_status: string;
  lead: Article | null;
  sections: Section[];
  investigations: InvestigationSummary[];
}

export interface FeedResponse {
  editions: Edition[];
  next_before: string | null;
}

export interface ArchiveEditionEntry {
  date: string;
  headline: string;
  article_count: number;
}

export interface ArchiveMonth {
  month: string;
  label: string;
  editions: ArchiveEditionEntry[];
}

export interface ArchiveIndexResponse {
  months: ArchiveMonth[];
}

export interface SearchResult {
  date: string;
  headline: string;
  blurb: string;
  section: string;
  href: string;
}

export interface SearchResponse {
  query: string;
  results: SearchResult[];
}

/** Non-2xx API response, keeping the status for 404/400 branches. */
export class ReaderApiError extends Error {
  readonly status: number;

  constructor(path: string, status: number, statusText: string) {
    super(`${path}: ${status} ${statusText}`);
    this.name = "ReaderApiError";
    this.status = status;
  }
}

/** Human-readable message for any thrown value, for error states. */
export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

async function getJSON<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    signal,
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new ReaderApiError(path, response.status, response.statusText);
  }
  return (await response.json()) as T;
}

/** Publication name and ordered sections shared with the classic pages. */
export function fetchMeta(signal?: AbortSignal): Promise<ReaderMeta> {
  return getJSON<ReaderMeta>("/meta", signal);
}

/**
 * One page of published editions, newest-first. `before` is the inclusive
 * cursor from the previous page's `next_before`; omit it for the newest page.
 */
export function fetchFeed(
  before: string | null = null,
  limit = 8,
  signal?: AbortSignal,
): Promise<FeedResponse> {
  const query = new URLSearchParams({ limit: String(limit) });
  if (before) query.set("before", before);
  return getJSON<FeedResponse>(`/feed?${query.toString()}`, signal);
}

/** Archive index: published editions grouped into months, newest first. */
export function fetchArchiveIndex(signal?: AbortSignal): Promise<ArchiveIndexResponse> {
  return getJSON<ArchiveIndexResponse>("/archive", signal);
}

/** Article-only projection of one archived edition; unknown dates throw a 404 ReaderApiError. */
export function fetchArchiveDay(date: string, signal?: AbortSignal): Promise<Edition> {
  return getJSON<Edition>(`/archive/${encodeURIComponent(date)}`, signal);
}

/** Full-text search over live and archived editions. */
export function fetchSearch(
  query: string,
  limit = 50,
  signal?: AbortSignal,
): Promise<SearchResponse> {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  return getJSON<SearchResponse>(`/search?${params.toString()}`, signal);
}
