// The players a card is about, and where their photos come from.
import type { Card } from '../api/types';

/** The one outside address the app loads pictures from. The content-security policy
 *  (headers.template) allows exactly this one; a test fails if the two drift apart. */
export const PHOTO_ORIGIN = 'https://a.espncdn.com';

/** ESPN's number for each player, from the reports the API sends (`espn_ids`). */
export type EspnIds = Record<string, string>;

export interface CardPlayer {
  id: string;
  name: string;
  /** Being added or dropped, on a move card. */
  move?: 'add' | 'drop';
}

/** A player's headshot from ESPN, cut to the size it is drawn at (twice over, for sharp screens),
 *  or null for a player ESPN has no number for. Only a plain number is ever put in the address. */
export function photoUrl(espnId: string | undefined): string | null {
  if (!espnId || !/^\d+$/.test(espnId)) return null;
  return `${PHOTO_ORIGIN}/combiner/i?img=/i/headshots/nba/players/full/${espnId}.png&w=176&h=128`;
}

const SUFFIX = /^(jr|sr|ii|iii|iv|v)\.?$/i;

/** "Jaren Jackson Jr." is JJ: the first letters of the first and last names. */
export function initialsOf(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const names = words.length > 1 ? words.filter((word) => !SUFFIX.test(word)) : words;
  const first = names[0];
  const last = names.length > 1 ? names[names.length - 1] : undefined;
  return [first, last].map((word) => Array.from(word ?? '')[0] ?? '').join('').toUpperCase() || '?';
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

/** The players whose photos lead a card: the two in a move, or the one a lock call is about. Read
 *  defensively: a card without them, or of any other kind, has none. */
export function playersOf(card: Card): CardPlayer[] {
  const data: Record<string, unknown> = card.data ?? {};
  const player = (id: unknown, name: unknown, move?: CardPlayer['move']): CardPlayer[] => {
    const playerId = text(id);
    const playerName = text(name);
    return playerId && playerName ? [{ id: playerId, name: playerName, ...(move && { move }) }] : [];
  };
  if (card.kind === 'move') {
    return [...player(data.add, data.add_name, 'add'), ...player(data.drop, data.drop_name, 'drop')];
  }
  if (card.kind === 'lock_or_pass') return player(data.player_id, data.player);
  return [];
}
