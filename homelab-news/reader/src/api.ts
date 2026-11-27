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

async function getJSON<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    signal,
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new Error(`${path}: ${response.status} ${response.statusText}`);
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
