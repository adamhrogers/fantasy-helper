import { useEffect, useSyncExternalStore } from 'react';

// How long this open took, from the phone starting to load the app: until a league's screen was
// drawn, and until it showed what the server says now. The menu shows both, because the target
// (under 2 seconds, ADR 0059) is about the real phone, which no test runs on. The check that runs on every
// change is e2e/open-time.spec.ts.

interface OpenTime {
  drawn: number | null;
  current: number | null;
}

let times: OpenTime = { drawn: null, current: null };
const listeners = new Set<() => void>();

function reached(step: keyof OpenTime): void {
  if (times[step] !== null) return; // only the first: later refreshes aren't an open
  times = { ...times, [step]: performance.now() };
  performance.mark(`fh-${step}`);
  listeners.forEach((listener) => listener());
}

/** Call from the league's screen: `drawn` once it has something to show, `current` once that came
 *  from the server during this open. */
export function useOpenTime(drawn: boolean, current: boolean): void {
  useEffect(() => {
    if (drawn) reached('drawn');
  }, [drawn]);
  useEffect(() => {
    if (drawn && current) reached('current');
  }, [drawn, current]);
}

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} s`;

/** "Opened in 0.4 s, up to date in 1.3 s", or '' before the first screen. */
export function useOpenTimeText(): string {
  const { drawn, current } = useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => times,
  );
  if (drawn === null) return '';
  return `Opened in ${seconds(drawn)}${current === null ? '' : `, up to date in ${seconds(current)}`}`;
}
