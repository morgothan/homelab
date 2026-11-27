/** Typed access to the read-only reader API served at /api/reader. */

import { API_BASE } from "./config";

export interface ReaderMeta {
  site_name: string;
  sections: string[];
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
