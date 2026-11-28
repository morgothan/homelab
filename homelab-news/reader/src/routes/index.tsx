import { For, Show, onSettled } from "solid-js";
import EditionBlock from "../components/EditionBlock";
import Sentinel from "../components/Sentinel";
import { createFeedStore } from "../feed";

/** Front Page: newest editions first, endless scroll, live top-edition poll. */
export default function FrontPage() {
  const store = createFeedStore();
  // An errored or exhausted feed has nothing more to advertise; the retry
  // control below replaces the sentinel at the point loading stopped.
  const sentinelDisabled = () => store.loading() || store.error() !== null;

  onSettled(() => {
    void store.loadMore();
    const timer = setInterval(() => void store.refreshLive(), 60_000);
    return () => clearInterval(timer);
  });

  return (
    <div class="feed">
      <Show when={store.loading() && store.editions().length === 0}>
        <p class="feed-loading">Loading the front page…</p>
      </Show>

      <Show when={store.editions().length === 0 && !store.loading() && store.error() === null}>
        <p class="feed-empty">No editions have been published yet.</p>
      </Show>

      <div class="feed-list">
        <For each={store.editions()}>
          {(edition) => <EditionBlock edition={edition} />}
        </For>
      </div>

      <Show when={store.error()}>
        {(error) => (
          <div class="feed-error" role="alert">
            <p>Could not load the front page: {error()}</p>
            <button class="feed-retry" onClick={() => void store.loadMore()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={store.exhausted() && store.editions().length > 0}>
        <p class="feed-exhausted">End of the archive — no earlier editions.</p>
      </Show>

      <Show when={!store.exhausted() && store.error() === null}>
        <Sentinel onVisible={() => void store.loadMore()} disabled={sentinelDisabled} />
      </Show>
    </div>
  );
}
