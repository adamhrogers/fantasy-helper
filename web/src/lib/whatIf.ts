// What the user has changed since the morning's report: locks tapped or undone, and games they say a
// player won't play. The server does the sums (ADR 0064); this only names the changes.
import type { LeagueScreen, LocksOut, MissedGame, PlayerAhead } from '../api/types';
import { weekday } from './chart';
import { lockedGame } from './locks';
import { dayList, lastName } from './screen';

const missedKey = ({ player_id, day }: MissedGame) => `${player_id} ${day}`;

export const isMissed = (missed: MissedGame[], game: MissedGame): boolean => missed.some((m) => missedKey(m) === missedKey(game));

export function toggled(missed: MissedGame[], game: MissedGame): MissedGame[] {
  return isMissed(missed, game) ? missed.filter((m) => missedKey(m) !== missedKey(game)) : [...missed, game];
}

/** Everything a chance to win depends on that the user can change, as text: two equal keys are the
 *  same question. */
export function changesKey(leagueId: string, screen: LeagueScreen, locks: LocksOut | null, missed: MissedGame[]): string {
  const starters = [...(screen.locks?.mine ?? []), ...(screen.locks?.theirs ?? [])];
  const locked = starters.map((starter) => `${starter.player_id} ${lockedGame(leagueId, starter, locks)?.game_id ?? ''}`);
  return [...locked, '|', ...missed.map(missedKey).sort()].join(',');
}

/** "Without Maxwell Thu and Sat, Mitchum Fri." */
export function withoutWhom(missed: MissedGame[], players: PlayerAhead[]): string {
  const parts = players.flatMap((player) => {
    const days = missed.filter((m) => m.player_id === player.player_id).map((m) => m.day);
    return days.length > 0 ? [`${lastName(player.name)} ${dayList(days.sort())}`] : [];
  });
  return parts.length > 0 ? `Without ${parts.join(', ')}.` : '';
}

/** "Thu", or in a matchup longer than a week, where a weekday comes twice, "Thu 12". */
export function gameDay(day: string, days: string[]): string {
  const twice = days.some((other) => other !== day && weekday(other) === weekday(day));
  return twice ? `${weekday(day)} ${Number(day.slice(-2))}` : weekday(day);
}
