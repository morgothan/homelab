import { createMemo, createSignal, Errored, For, Loading, onSettled, Show, type Accessor } from "solid-js";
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

/** Archive search: typed query, 250 ms debounce, stale requests aborted. */
export function SearchPage(props: SearchPageProps) {
  const initialQuery = props.initialQuery ?? "";
  const [query, setQuery] = createSignal(initialQuery);
  const [debounced, setDebounced] = createSignal(initialQuery.trim());
  let timer: ReturnType<typeof setTimeout> | undefined;
  let controller: AbortController | undefined;

  // Lifecycle cleanup, not per-call: the component owns both the timer and the
  // in-flight request.
  onSettled(() => () => {
    clearTimeout(timer);
    controller?.abort();
  });

  const response = createMemo<SearchResponse | null>(() => {
    // A new query supersedes the request it replaces; abort it so the server
    // stops work and a late landing cannot win.
    controller?.abort();
    controller = undefined;

    const text = debounced().trim();
    if (!text) return null;

    controller = new AbortController();
    return fetchSearch(text, 50, controller.signal);
  });

  function schedule(value: string) {
    setQuery(value);
    clearTimeout(timer);
    timer = setTimeout(() => {
      setDebounced(value);
      props.onQueryChange?.(value.trim());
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

      <Errored
        fallback={(error, reset) => (
          <div class="search-error" role="alert">
            <p>Search failed: {errorMessage(error())}</p>
            <button class="search-retry" onClick={() => reset()}>
              Try again
            </button>
          </div>
        )}
      >
        <Loading fallback={<p class="search-loading">Searching…</p>} on={debounced()}>
          <Show
            when={response()}
            fallback={<p class="search-prompt">Type a query to search the archive.</p>}
          >
            {(payload) => <SearchResults response={payload} />}
          </Show>
        </Loading>
      </Errored>
    </article>
  );
}

/** Route wrapper: seeds `?q=` on mount and replaces the URL as queries settle. */
export default function SearchRoute() {
  const [params, setParams] = useSearchParams();
  return (
    <SearchPage
      initialQuery={typeof params.q === "string" ? params.q : ""}
      onQueryChange={(query) => setParams({ q: query || undefined }, { replace: true })}
    />
  );
}
