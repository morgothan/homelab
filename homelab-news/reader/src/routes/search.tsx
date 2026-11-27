import {
  createSignal,
  For,
  onSettled,
  Show,
  untrack,
  type Accessor,
} from "solid-js";
import { useSearchParams } from "@solidjs/router";
import { errorMessage, fetchSearch, type SearchResponse } from "../api";
import { navHref } from "../config";
import { shortDate } from "../dates";

/** Quiet period before a typed query is sent, in milliseconds. */
const SEARCH_DEBOUNCE_MS = 250;

export interface SearchPageProps {
  /** Query from the URL (`?q=`) on first render. */
  initialQuery?: string;
  /** Called once a typed query settles, so the route can mirror it in the URL. */
  onQueryChange?: (query: string) => void;
}

function SearchResults(props: { response: Accessor<SearchResponse> }) {
  return (
    <Show
      when={props.response().results.length > 0}
      fallback={<p class="search-empty">No results for “{props.response().query.trim()}”.</p>}
    >
      <ol class="search-results">
        <For each={props.response().results}>
          {(result) => (
            <li class="search-result">
              <p class="search-result-meta">
                <span class="search-result-section">{result.section}</span>
                <span class="search-result-date">{shortDate(result.date)}</span>
              </p>
              <a class="search-result-headline" href={navHref(result.href)}>
                {result.headline}
              </a>
              <Show when={result.blurb}>
                <p class="search-result-blurb">{result.blurb}</p>
              </Show>
            </li>
          )}
        </For>
      </ol>
    </Show>
  );
}

/**
 * Archive search: typed query, 250 ms debounce, stale requests aborted.
 *
 * The fetch is tracked explicitly (generation + AbortController) instead of an
 * async computation whose flight can be superseded while the UI waits, so a
 * slow real response always lands on the results branch.
 */
export function SearchPage(props: SearchPageProps) {
  const initialQuery = props.initialQuery ?? "";
  const [query, setQuery] = createSignal(initialQuery);
  const [debounced, setDebounced] = createSignal(initialQuery.trim());
  const [response, setResponse] = createSignal<SearchResponse | null>(null);
  const [loading, setLoading] = createSignal(initialQuery.trim().length > 0);
  const [error, setError] = createSignal<unknown>(null);
  let timer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;
  let generation = 0;

  async function runSearch(text: string) {
    controller?.abort();
    const request = ++generation;
    const next = new AbortController();
    controller = next;

    if (!text) {
      setLoading(false);
      setError(null);
      setResponse(null);
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const payload = await fetchSearch(text, 50, next.signal);
      if (request !== generation) return;
      setResponse(payload);
    } catch (failure) {
      if (request !== generation) return;
      if (failure instanceof DOMException && failure.name === "AbortError") return;
      setError(failure);
    } finally {
      if (request === generation) setLoading(false);
    }
  }

  onSettled(() => {
    void runSearch(debounced());
    return () => {
      clearTimeout(timer);
      controller?.abort();
    };
  });

  function schedule(value: string) {
    setQuery(value);
    clearTimeout(timer);
    timer = setTimeout(() => {
      setDebounced(value);
      props.onQueryChange?.(value.trim());
      void runSearch(value.trim());
    }, SEARCH_DEBOUNCE_MS);
  }

  return (
    <article class="search-page">
      <header class="search-intro">
        <p class="kicker">Search</p>
        <h1 class="page-title">Find it in the archive.</h1>
        <p class="page-deck">Search headlines and decks across every published edition.</p>
      </header>

      <div class="search-box">
        <label class="search-label" for="search-input">
          Search the archive
        </label>
        <input
          id="search-input"
          class="search-input"
          type="search"
          value={query()}
          placeholder="Council budget…"
          onInput={(event) => schedule(event.currentTarget.value)}
        />
      </div>

      <Show
        when={error()}
        fallback={
          <Show
            when={loading()}
            fallback={
              <Show
                when={response()}
                fallback={<p class="search-prompt">Type a query to search the archive.</p>}
              >
                {(payload) => <SearchResults response={payload} />}
              </Show>
            }
          >
            <p class="search-loading">Searching…</p>
          </Show>
        }
      >
        {(failure) => (
          <div class="search-error" role="alert">
            <p>Search failed: {errorMessage(failure())}</p>
            <button class="search-retry" onClick={() => void runSearch(debounced())}>
              Try again
            </button>
          </div>
        )}
      </Show>
    </article>
  );
}

/** Route wrapper: seeds `?q=` on mount and replaces the URL as queries settle. */
export default function SearchRoute() {
  const [params, setParams] = useSearchParams();
  return (
    <SearchPage
      initialQuery={untrack(() => (typeof params.q === "string" ? params.q : ""))}
      onQueryChange={(query) => setParams({ q: query || undefined }, { replace: true })}
    />
  );
}
