import { render } from "@solidjs/web";
import { afterEach, describe, expect, it, vi } from "vitest";
import Sentinel from "./Sentinel";

let dispose: (() => void) | undefined;

afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

class FakeObserver {
  static instances: FakeObserver[] = [];
  callback: IntersectionObserverCallback;
  elements: Element[] = [];
  disconnected = false;
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
    FakeObserver.instances.push(this);
  }
  observe(element: Element) {
    this.elements.push(element);
  }
  disconnect() {
    this.disconnected = true;
  }
  unobserve() {}
  takeRecords() {
    return [];
  }
  get root() {
    return null;
  }
  get rootMargin() {
    return "600px";
  }
  get thresholds() {
    return [0];
  }
  fire(isIntersecting: boolean) {
    this.callback(
      this.elements.map((target) => ({ isIntersecting, target }) as IntersectionObserverEntry),
      this as unknown as IntersectionObserver,
    );
  }
}

function mount(onVisible: () => void, disabled?: () => boolean) {
  FakeObserver.instances = [];
  vi.stubGlobal("IntersectionObserver", FakeObserver);
  const container = document.body.appendChild(document.createElement("div"));
  dispose = render(() => <Sentinel onVisible={onVisible} disabled={disabled} />, container);
  return container;
}

function latest(): FakeObserver {
  return FakeObserver.instances.at(-1)!;
}

describe("Sentinel", () => {
  it("calls onVisible when the sentinel intersects", () => {
    const onVisible = vi.fn();
    const container = mount(onVisible);
    expect(container.querySelector(".feed-sentinel")).not.toBeNull();
    expect(latest().elements).toHaveLength(1);
    latest().fire(true);
    expect(onVisible).toHaveBeenCalledTimes(1);
  });

  it("does not call onVisible while disabled", () => {
    const onVisible = vi.fn();
    mount(onVisible, () => true);
    latest().fire(true);
    expect(onVisible).not.toHaveBeenCalled();
  });

  it("disconnects the observer on cleanup", () => {
    mount(() => {});
    const observer = latest();
    dispose?.();
    dispose = undefined;
    expect(observer.disconnected).toBe(true);
  });
});
