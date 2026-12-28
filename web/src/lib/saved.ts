import type { LocksOut, Me, ReportsOut } from '../api/types';
import { remember, remembered } from '../look/device';

// The last screen's data, kept on this phone so the app opens on it at once and then replaces it
// with what the server says now (ADR 0059). It is only ever shown to someone still signed in on this
// phone (App.tsx), and signing out deletes it.

const SAVED_KEY = 'fh-last-open';

export interface Saved {
  me: Me;
  daily: ReportsOut;
  locks: LocksOut | null;
  /** When the server sent it. */
  at: Date;
}

export function save(saved: Saved): void {
  // An old copy is worse than none: if this one doesn't fit, nothing is left behind.
  forget();
  remember(SAVED_KEY, JSON.stringify({ build: __APP_BUILD__, ...saved }));
}

/** The saved copy, or null. One written by another version of the app is ignored: its shape may
 *  not be what this version draws. */
export function readSaved(): Saved | null {
  try {
    const found = JSON.parse(remembered(SAVED_KEY) ?? 'null') as (Omit<Saved, 'at'> & { build: string; at: string }) | null;
    if (!found || found.build !== __APP_BUILD__) return null;
    const at = new Date(found.at);
    if (!found.me || !found.daily || Number.isNaN(at.getTime())) return null;
    return { me: found.me, daily: found.daily, locks: found.locks, at };
  } catch {
    return null;
  }
}

export function forget(): void {
  try {
    window.localStorage.removeItem(SAVED_KEY);
  } catch {
    // Storage is switched off, so nothing was saved.
  }
}
