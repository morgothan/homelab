import { For, Show } from "solid-js";
import { fetchServices, type ServiceSummary } from "../api";
import { navHref } from "../config";
import { createLiveResource } from "../live";

/** The ledger rolls up once an hour. */
const REFRESH_INTERVAL_MS = 3_600_000;

function countLabel(count: number, singular: string): string {
  return `${count} ${count === 1 ? singular : `${singular}s`}`;
}

/** Count-descending, preserving the API's order for ties. */
function sortedServices(services: ServiceSummary[]): ServiceSummary[] {
  return services.slice().sort((left, right) => right.count - left.count);
}

/** Services: every service in the ledger, linked to its event timeline. */
export default function ServicesPage() {
  const services = createLiveResource(fetchServices, { intervalMs: REFRESH_INTERVAL_MS });

  return (
    <article class="services-page">
      <header class="page-intro">
        <p class="kicker">Services</p>
        <h1 class="page-title">The service ledger.</h1>
        <p class="page-deck">
          Every service with recorded operational events, busiest first; each opens its
          newest-first event timeline.
        </p>
      </header>

      <Show when={services.error()}>
        {(error) => (
          <div class="services-error" role="alert">
            <p>Could not load services: {error()}</p>
            <button class="services-retry" onClick={() => void services.refresh()}>
              Try again
            </button>
          </div>
        )}
      </Show>

      <Show when={services.loading() && services.data() === null}>
        <p class="services-loading">Loading services…</p>
      </Show>

      <Show when={services.data()}>
        {(response) => {
          const rows = () => sortedServices(response().services);
          return (
            <Show
              when={rows().length > 0}
              fallback={<p class="services-empty">No operational events recorded yet.</p>}
            >
              <ol class="service-list">
                <For each={rows()}>
                  {(service) => (
                    <li class="service-row">
                      <a
                        class="service-link"
                        href={navHref(`/service/${encodeURIComponent(service.name)}`)}
                      >
                        <span class="service-name">{service.name}</span>
                        <span class="service-count">
                          {countLabel(service.count, "event")}
                        </span>
                      </a>
                    </li>
                  )}
                </For>
              </ol>
            </Show>
          );
        }}
      </Show>
    </article>
  );
}
