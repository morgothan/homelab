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
  /** Matching investigation report id; links to the investigation desk instead of the archive. */
  investigation_id?: string;
  /** Stable per-edition article fingerprint; links to the on-demand investigation page. */
  article_id?: string;
  /** Site path to a story image (chart or poster); rendered unchanged. */
  image?: string;
  /** Alt text for the story image. */
  image_alt?: string;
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
  /** True when the day is served from the live edition before it is archived. */
  live?: boolean;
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

/** Rolling edition served by Current Events, with its own refresh cadence in seconds. */
export interface CurrentResponse {
  edition: Edition | null;
  built_at: string;
  refresh_interval: number;
}

export interface WireUpdate {
  package: string;
  new_version: string;
}

export interface WireSource {
  label: string;
  status: string;
  ts: string;
  updates: WireUpdate[];
  error: string;
}

export interface WireDockerUpdate {
  host: string;
  container: string;
  image: string;
  new_version: string;
  /** Tooltip text describing how to apply the update. */
  howto: string;
}

export interface WireResponse {
  checked_at: string;
  articles: Article[];
  sources: WireSource[];
  docker_updates: WireDockerUpdate[];
  alerts: string[];
}

export interface MediaAddition {
  title: string;
  href: string | null;
}

export interface DupeEpisode {
  season: number;
  episode: number;
  title: string;
  path: string;
}

export interface DupeGroup {
  series: string;
  episodes: DupeEpisode[];
}

export interface LangFlag {
  series: string;
  season: number;
  episode: number;
  title: string;
  expected_lang: string;
  actual_lang: string;
  path: string;
}

export interface LibraryScan {
  generated_at: string;
  confirmed_dupes: DupeGroup[];
  lang_flags: LangFlag[];
}

export interface EntertainmentResponse {
  refreshed_at: string;
  additions: MediaAddition[];
  library_scan: LibraryScan | null;
}

export interface Ban {
  ip: string;
  banned_since: string;
  expires_at: string;
  blocked_for: string;
  expires_in: string;
  hit_count: number;
  paths: string[];
  category: string;
  offense_count?: number;
  source?: string;
}

export interface Intel {
  country_code?: string;
  country?: string;
  city?: string;
  org?: string;
  isp?: string;
  asn?: string;
  abuse_score?: number;
  usage_type?: string;
  crowdsec_score?: number;
  crowdsec_noise?: number;
}

export interface AsnBlock {
  asn: string;
  org: string;
  blocked_at: string;
  cf_rule_id: string;
  notes: string;
}

export interface AsnSuggestion {
  asn: string;
  org: string;
  ip_count: number;
  avg_abuse: number;
  usage_type: string;
  crowdsec_count: number;
  ips: string[];
  large_asn?: boolean;
}

export interface BlotterResponse {
  cf: Ban[];
  cs: Ban[];
  cs_total: number;
  probes: unknown[];
  intel: Record<string, Intel>;
  asn_blocks: AsnBlock[];
  asn_suggestions: AsnSuggestion[];
}

export interface TrendFinding {
  window: string;
  direction: string;
  confidence: string;
  title: string;
  summary: string;
  evidence_dates: string[];
}

export interface Measurement {
  editions: number;
  articles: number;
  operational_events: number;
  top_sections: { section: string; articles: number }[];
  top_services: { service: string; events: number }[];
  events_by_severity?: Record<string, number>;
}

export interface TrendIntelligence {
  overview: string;
  generated_at: string;
  archive_range: { editions: number };
  measurements: Record<string, Measurement>;
  findings: TrendFinding[];
  watchlist: string[];
}

/** One period digest; the scope's key field (year/month/week_start) is set instead of `period`. */
export interface TrendReport {
  year?: string;
  month?: string;
  week_start?: string;
  period?: string;
  built_at: string;
  articles: Article[];
  ban_summary?: string[];
}

export interface TrendsResponse {
  intelligence: TrendIntelligence | null;
  periodic: { yearly: TrendReport[]; monthly: TrendReport[]; weekly: TrendReport[] };
}

export interface ServiceSummary {
  name: string;
  count: number;
}

export interface ServiceEvent {
  event_id: string;
  service: string;
  event_type: string;
  observed_at: string;
  severity: string;
  source: string;
  attributes: Record<string, unknown>;
}

export interface ServicesResponse {
  services: ServiceSummary[];
}

export interface ServiceResponse {
  name: string;
  total: number;
  events: ServiceEvent[];
  has_more: boolean;
}

/** One filed report's full analysis, extending its feed summary card. */
export interface InvestigationReport extends InvestigationSummary {
  finding: string;
  impact: string;
  evidence: string[];
  alternatives: string[];
  next_checks: string[];
  limitations: string;
  triage_reason: string;
  /** Copy-paste brief for a deeper manual investigation; full-report payloads only. */
  handoff_prompt?: string;
}

/** A cluster of reports describing the same incident, identified by its newest report. */
export interface InvestigationGroupSummary {
  group_id: string;
  count: number;
  latest: InvestigationSummary;
}

/** One page of a group's full reports, newest-first. */
export interface InvestigationGroup {
  group_id: string;
  count: number;
  reports: InvestigationReport[];
  has_more: boolean;
}

export interface InvestigationsResponse {
  total: number;
  groups: InvestigationGroupSummary[];
}

export interface InvestigationDetailResponse {
  report: InvestigationReport;
}

/** Reader-facing copy of the story an on-demand investigation analyzes. */
export interface InvestigationStory {
  headline: string;
  blurb: string;
  section: string;
  /** Optional story image served from /images; absent when the story has none. */
  image?: string;
  image_alt?: string;
}

/** Reply to a start request: a cached/complete report, queued work, or a refusal. */
export interface StartInvestigationResponse {
  status: "complete" | "queued" | "running" | "ineligible" | "stale" | "error" | "busy";
  story?: InvestigationStory;
  report?: InvestigationReport;
  reason?: string;
}

/** Poll reply for a started investigation; `missing` means no job and no cached report. */
export interface InvestigationStatusResponse {
  status: "missing" | "queued" | "running" | "complete" | "error";
  report?: InvestigationReport;
  reason?: string;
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

/** Publication name and ordered sections from the server config. */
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

/** Rolling Current Events edition; absent until the rolling report has run. */
export function fetchCurrent(signal?: AbortSignal): Promise<CurrentResponse> {
  return getJSON<CurrentResponse>("/current", signal);
}

/** Wire bulletin: articles, source checks, Docker image updates, and alerts. */
export function fetchWire(signal?: AbortSignal): Promise<WireResponse> {
  return getJSON<WireResponse>("/wire", signal);
}

/** Recent media additions plus the latest media-library scan snapshot. */
export function fetchEntertainment(signal?: AbortSignal): Promise<EntertainmentResponse> {
  return getJSON<EntertainmentResponse>("/entertainment", signal);
}

/** Trend intelligence snapshot plus yearly, monthly, and weekly reports. */
export function fetchTrends(signal?: AbortSignal): Promise<TrendsResponse> {
  return getJSON<TrendsResponse>("/trends", signal);
}

/** Known services ordered by event count descending. */
export function fetchServices(signal?: AbortSignal): Promise<ServicesResponse> {
  return getJSON<ServicesResponse>("/services", signal);
}

/** One page of a service's events, newest-first; unknown services throw a 404 ReaderApiError. */
export function fetchService(
  name: string,
  offset = 0,
  limit = 100,
  signal?: AbortSignal,
): Promise<ServiceResponse> {
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  return getJSON<ServiceResponse>(
    `/service/${encodeURIComponent(name)}?${params.toString()}`,
    signal,
  );
}

/** One page of investigation group summaries, newest incident first. */
export function fetchInvestigations(
  offset = 0,
  limit = 20,
  signal?: AbortSignal,
): Promise<InvestigationsResponse> {
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  return getJSON<InvestigationsResponse>(`/investigations?${params.toString()}`, signal);
}

/** One page of a group's full reports; unknown groups throw a 404 ReaderApiError. */
export function fetchInvestigationGroup(
  groupId: string,
  offset = 0,
  limit = 50,
  signal?: AbortSignal,
): Promise<InvestigationGroup> {
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  return getJSON<InvestigationGroup>(
    `/investigations/group/${encodeURIComponent(groupId)}?${params.toString()}`,
    signal,
  );
}

/** One report by id for direct links; unknown ids throw a 404 ReaderApiError. */
export function fetchInvestigation(
  reportId: string,
  signal?: AbortSignal,
): Promise<InvestigationDetailResponse> {
  return getJSON<InvestigationDetailResponse>(
    `/investigations/${encodeURIComponent(reportId)}`,
    signal,
  );
}

/**
 * Start (or join) an on-demand investigation for one edition article.
 * Refusals (ineligible, error, busy) carry a typed body despite their non-2xx
 * status, so the reply is read before the status is checked.
 */
export async function startInvestigation(
  articleId: string,
  date: string,
  signal?: AbortSignal,
): Promise<StartInvestigationResponse> {
  const path = "/investigations/start";
  const response = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    signal,
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ article_id: articleId, date }),
  });
  const payload = await response.json().catch(() => null);
  if (payload && typeof payload.status === "string") {
    return payload as StartInvestigationResponse;
  }
  throw new ReaderApiError(path, response.status, response.statusText);
}

/** Poll one started investigation for its report or refusal. */
export function fetchInvestigationStatus(
  articleId: string,
  date: string,
  signal?: AbortSignal,
): Promise<InvestigationStatusResponse> {
  const params = new URLSearchParams({ date });
  return getJSON<InvestigationStatusResponse>(
    `/investigations/status/${encodeURIComponent(articleId)}?${params.toString()}`,
    signal,
  );
}

/** One page of active bans; `offset` slices the CrowdSec list. */
export function fetchBlotter(
  offset = 0,
  limit = 50,
  signal?: AbortSignal,
): Promise<BlotterResponse> {
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  return getJSON<BlotterResponse>(`/blotter?${params.toString()}`, signal);
}

export interface ArchiveReportIssue {
  source: string;
  level: string;
  count: number;
  message: string;
  first_seen: string;
  last_seen: string;
}

export interface ArchiveReportLog {
  issues: ArchiveReportIssue[];
  analysis: string;
}

export interface ArchiveReport {
  date: string;
  docker: ArchiveReportLog;
  loki: ArchiveReportLog;
  bans: { cf: Ban[]; cs: Ban[]; cs_total: number; has_more: boolean };
}

/** One archived day's operational report; `offset` slices the CrowdSec bans. */
export function fetchArchiveReport(
  date: string,
  offset = 0,
  signal?: AbortSignal,
): Promise<ArchiveReport> {
  const params = new URLSearchParams({ offset: String(offset) });
  return getJSON<ArchiveReport>(
    `/archive/${encodeURIComponent(date)}/report?${params.toString()}`,
    signal,
  );
}
