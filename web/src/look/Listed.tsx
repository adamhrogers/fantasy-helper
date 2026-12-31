import { createContext, use } from 'react';
import type { LeagueScreen } from '../api/types';

/** Who was listed out, suspended or day to day this morning, by player id. A context, because a
 *  player shows in most parts of the screen. */
export const ListedContext = createContext<LeagueScreen['listed'] | undefined>({});

const WORDS = { out: 'Out', suspended: 'Suspended', day_to_day: 'Day to day' };

/** The word for a player's label, or null: he isn't listed. */
export function useListed(): (playerId: string) => string | null {
  const listed = use(ListedContext);
  return (playerId) => {
    const status = listed?.[playerId];
    return status && status !== 'active' ? WORDS[status] : null;
  };
}

/** The same word inside a longer label for a screen reader: "A Player (out)". */
export const listedWords = (word: string | null) => (word ? ` (${word.toLowerCase()})` : '');

/** The label beside a player's name. It never says that a number near it is lower: a move keeps the
 *  gain it was first logged with this week, which can be from before he was listed (ADR 0063). */
export function Listed({ id }: { id: string }) {
  const word = useListed()(id);
  if (!word) return null;
  return <em className={`lk-listed${word === WORDS.day_to_day ? '' : ' lk-listed-out'}`}>{word}</em>;
}
