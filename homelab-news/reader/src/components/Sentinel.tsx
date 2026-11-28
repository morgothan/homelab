import { createEffect, onSettled, untrack } from "solid-js";

export interface SentinelProps {
  /** Called whenever the sentinel is visible and not disabled. */
  onVisible: () => void;
  /** True while a page is in flight, exhausted, or in an error state. */
  disabled?: () => boolean;
  rootMargin?: string;
  label?: string;
}

/**
 * IntersectionObserver-driven load trigger. Re-observing after each completed
 * page reports current visibility again, so a short page keeps filling even
 * when the sentinel never leaves the viewport.
 */
export default function Sentinel(props: SentinelProps) {
  let element: HTMLDivElement | undefined;
  let observer: IntersectionObserver | undefined;

  function observe(): void {
    observer?.disconnect();
    observer = undefined;
    if (typeof IntersectionObserver === "undefined" || !element) return;
    observer = new IntersectionObserver(
      (entries) => {
        // Observer fires outside tracking; these reads are one-time snapshots.
        if (untrack(() => props.disabled?.() ?? false)) return;
        if (entries.some((entry) => entry.isIntersecting)) {
          untrack(() => props.onVisible());
        }
      },
      { rootMargin: props.rootMargin ?? "600px" },
    );
    observer.observe(element);
  }

  onSettled(() => {
    observe();
    return () => observer?.disconnect();
  });

  // Re-observing whenever loading finishes reports the sentinel again.
  createEffect(
    () => props.disabled?.() ?? false,
    (disabled) => {
      if (!disabled) observe();
    },
  );

  return (
    <div class="feed-sentinel" ref={element} role="status">
      {props.label ?? "Loading earlier editions…"}
    </div>
  );
}
