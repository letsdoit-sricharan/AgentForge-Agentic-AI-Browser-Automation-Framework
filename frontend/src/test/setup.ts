import { afterEach } from 'vitest';
import { cleanup, configure } from '@testing-library/react';

// findBy/waitFor give up after 1 s by default. With every test file running in
// parallel a first render can take longer (NotificationBell failed 2 in 6 full
// runs); a test that passes still finishes as soon as the element is there.
configure({ asyncUtilTimeout: 5_000 });

/** jsdom has no EventSource: tests drive this one with `emit` and `fail`. */
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  closed = false;
  onerror: ((e: Event) => void) | null = null;
  private listeners = new Map<string, ((e: MessageEvent) => void)[]>();

  withCredentials: boolean;

  constructor(url: string, init?: { withCredentials?: boolean }) {
    this.url = url;
    this.withCredentials = Boolean(init?.withCredentials);
    FakeEventSource.instances.push(this);
  }

  addEventListener(kind: string, listener: (e: MessageEvent) => void) {
    this.listeners.set(kind, [...(this.listeners.get(kind) ?? []), listener]);
  }

  close() {
    this.closed = true;
  }

  emit(kind: string, data: unknown) {
    const event = new MessageEvent(kind, { data: JSON.stringify(data) });
    for (const listener of this.listeners.get(kind) ?? []) listener(event);
  }

  fail() {
    this.onerror?.(new Event('error'));
  }

  static latest(): FakeEventSource | undefined {
    return FakeEventSource.instances[FakeEventSource.instances.length - 1];
  }
}

(globalThis as unknown as { EventSource: unknown }).EventSource = FakeEventSource;

afterEach(() => {
  cleanup();
  FakeEventSource.instances = [];
});
