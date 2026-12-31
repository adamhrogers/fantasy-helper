// The user's takes: what to show for each, and the one being written.
import type { FoundPlayer, Take, TakeBody } from '../api/types';
import { formatDay, todayIn } from './freshness';

export const WORDS_MAX = 1000; // the server's limit (domain/takes.py)

/** null is the rest of the season. */
export type Lasts = TakeBody['horizon_days'];
export const LASTS: { value: Lasts; name: string }[] = [
  { value: null, name: 'Rest of season' },
  { value: 30, name: '30 days' },
  { value: 14, name: '14 days' },
  { value: 7, name: '7 days' },
];

export const SURE = ['A hunch', 'Leaning', 'Fairly sure', 'Very sure', 'Certain'] as const;

export function sureWord(conviction: number | null): string {
  return (conviction && SURE[conviction - 1]) || '';
}

/** A take as it is being written: a player and the user's own words. The rest is optional, and
 *  nothing is picked for the user but how long it lasts. */
export interface Draft {
  player: FoundPlayer | null;
  /** Against what the app expects of him. */
  direction: TakeBody['direction'];
  lasts: Lasts;
  sure: number | null;
  words: string;
  /** The take this one replaces. */
  replaces: string | null;
}

export const NEW_DRAFT: Draft = { player: null, direction: null, lasts: null, sure: null, words: '', replaces: null };

/** Whether there is anything in it that would be lost. */
export function started(draft: Draft | null): boolean {
  return draft !== null && Boolean(draft.player || draft.direction || draft.lasts || draft.sure || draft.replaces || draft.words.trim());
}

/** Changing one's mind starts from the take as it was. */
export function draftFrom(take: Take): Draft {
  return {
    player: { id: take.player_id, name: take.player_name, team: null, positions: [], espn_id: take.espn_id },
    direction: take.direction,
    lasts: take.horizon_days,
    sure: take.conviction,
    words: take.text,
    replaces: take.id,
  };
}

/** What to send, or what is still missing. */
export function bodyOf(draft: Draft): { body: TakeBody } | { missing: string } {
  const { player, direction, sure } = draft;
  const text = draft.words.replace(/\s+/g, ' ').trim(); // a take is one line
  if (!player) return { missing: 'Pick a player.' };
  if (!text) return { missing: 'Write your take first.' };
  return {
    body: { player_id: player.id, direction, horizon_days: draft.lasts, conviction: sure, text, supersedes_id: draft.replaces },
  };
}

/** What the user thinks now, and what they thought before or whose time is up. */
export function sortTakes(takes: Take[], now: Date): { current: Take[]; earlier: Take[] } {
  const holds = (take: Take) => !take.superseded_by_id && (take.window_end === null || new Date(take.window_end) > now);
  return { current: takes.filter(holds), earlier: takes.filter((take) => !holds(take)) };
}

export function untilWhen(take: Take, timeZone: string): string {
  if (take.horizon_days === null) return 'Rest of season';
  return take.window_end ? `Until ${formatDay(todayIn(timeZone, new Date(take.window_end)))}` : '';
}

/** The take at the end of the line that starts with this one, or null when nothing replaced it. */
export function latestAfter(takes: Take[], id: string): Take | null {
  const next = takes.find((take) => take.supersedes_id === id);
  return next ? (latestAfter(takes, next.id) ?? next) : null;
}
