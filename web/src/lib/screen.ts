// The numbers behind each league's screen. Every one was computed by the server and saved with
// the morning's report (ADR 0054); this file only reads, words and places them, with no drawing.
import type { Card, CategoryBar, CategoryBoard, LastNight, LeagueScreen, PlayerNight, ReportDocument, RosterPlayer } from '../api/types';
import { formatPoints, matchupDay, weekday } from './chart';

// ------------------------------------------------------------------------------------ numbers

/** One decimal, as the report's text writes it: a tie goes to the even digit (Python's `:.1f`). */
export function tenths(value: number): string {
  const quarters = value * 4;
  // Only a number ending in exactly .25 or .75 is a tie at one decimal.
  if (Number.isInteger(quarters) && quarters % 2 !== 0) {
    const down = Math.floor(value * 10);
    return minus(((down % 2 === 0 ? down : down + 1) / 10).toFixed(1));
  }
  return minus(value.toFixed(1));
}

/** The same, always with its sign: "+18.4", "−2.0". */
export function signed(value: number): string {
  const text = tenths(value);
  return text.startsWith('−') ? text : `+${text}`;
}

/** A real minus sign, and "1,682.0" for a week's total. */
function minus(text: string): string {
  return text === '-0.0' ? '0.0' : text.replace('-', '−').replace(/\B(?=(\d{3})+\.)/g, ',');
}

/** "66%" for 0.66. */
export function percent(share: number): string {
  return `${formatPoints(share * 100)}%`;
}

function count(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

// ------------------------------------------------------------------------------------ names

/** Everything after the first name: "Gilgeous-Alexander", "Smith Jr.". A single name stays. */
export function lastName(name: string): string {
  const [first = '', ...rest] = name.trim().split(/\s+/);
  return rest.length > 0 ? rest.join(' ') : first;
}

/** "J. Williams": short, and still tells two players with the same last name apart (mostly). */
export function shortName(name: string): string {
  const words = name.trim().split(/\s+/);
  return words.length > 1 ? `${Array.from(words[0] ?? '')[0] ?? ''}. ${lastName(name)}` : name.trim();
}

/** "Rivals’" and "The Squad’s". */
export function possessive(name: string): string {
  return /s$/i.test(name) ? `${name}’` : `${name}’s`;
}

/** Ends it with a period, unless it already has one ("Smith Jr."). */
export function sentence(text: string): string {
  return /[.!?…]$/.test(text) ? text : `${text}.`;
}

/** "Thu", "Thu and Sat", "Thu, Fri and Sat". `start` is the matchup's first day, where the matchup
 *  can run past a week. */
export function dayList(days: string[], start?: string): string {
  const names = days.map((day) => (start ? matchupDay(day, start) : weekday(day)));
  const last = names.pop();
  if (last === undefined) return '';
  return names.length > 0 ? `${names.join(', ')} and ${last}` : last;
}

// ------------------------------------------------------------------------------------ the league

/** The league's screen, when there is one this version can draw. A report saved before screens
 *  existed, a lock-in league whose locks couldn't be loaded, and a kind of screen added later show
 *  the report's cards instead. */
export function screenOf(report: ReportDocument | null): LeagueScreen | null {
  const screen = report?.screen;
  switch (screen?.mode) {
    case 'points':
    case 'categories':
      return screen;
    case 'lock_in':
      return screen.locks ? screen : null;
    default:
      return null;
  }
}

/** How many moves are worth a look: Claude's picks, or on a day without Claude the engine's. A move
 *  Claude passed on is shown on the screen, but isn't something to do. */
export function movesToDo(screen: LeagueScreen): number {
  if (!screen.summary) return screen.moves.length;
  return screen.moves.filter((move) => move.source === 'claude').length;
}

const NIGHT_CARDS = new Set([
  'daily-matchup',
  'daily-my-team',
  'daily-standouts',
  'daily-pickups',
  'daily-surprises',
  'daily-quiet',
  'daily-no-games',
]);

/** Cards a lock-in screen draws as its score, buttons and lists. The side by side table is no longer
 *  written (ADR 0056), and one in a report saved before that is left out on purpose. */
const LOCK_CARDS = new Set(['lock-in-recap', 'lock-in-none', 'head-to-head']);

/** The report's cards the screen has no place for, so they are shown as cards under More
 *  and nothing goes missing quietly: a kind added later, or a card about a part of the screen that
 *  couldn't be built. */
export function otherCards(report: ReportDocument, screen: LeagueScreen): Card[] {
  const moves = new Set(screen.moves.map((move) => move.recommendation_id));
  const season = new Set(screen.season?.moves.map((move) => move.recommendation_id));
  const calls = new Set(screen.locks?.mine.map((starter) => starter.advice?.recommendation_id));
  const shown = (card: Card): boolean => {
    if (card.id === 'ai-summary') return Boolean(screen.summary);
    if (card.id === 'ai-recap') return Boolean(screen.recap);
    if (card.id === 'engine-plan') return screen.moves.some((move) => move.source === 'engine');
    if (card.kind === 'season_move') return Boolean(card.recommendation_id && season.has(card.recommendation_id));
    if (card.kind === 'move') return Boolean(card.recommendation_id && moves.has(card.recommendation_id));
    if (card.id === 'daily-mismatch') return screen.warnings.length > 0; // under the yellow line
    if (card.kind === 'lock_or_pass') return Boolean(card.recommendation_id && calls.has(card.recommendation_id));
    if (card.id === 'opponent-locks') return Boolean(screen.locks?.theirs.length);
    if (LOCK_CARDS.has(card.id)) return Boolean(screen.locks);
    // In a categories league the matchup card is about the bars, not the night.
    if (card.id === 'daily-matchup' && screen.mode === 'categories') return Boolean(screen.categories);
    return NIGHT_CARDS.has(card.id) && Boolean(screen.night);
  };
  return report.cards.filter((card) => !shown(card));
}

/** "Week 3 final: you won, 1,682.0 to 1,651.0", on the morning after a matchup's last day. The
 *  screen's own numbers are already the new week's by then, so it comes from the recap card. */
export function weekFinal(report: ReportDocument): string | null {
  const data = report.cards.find((card) => card.id === 'daily-matchup')?.data as
    | { final?: unknown; week?: unknown; me?: { week_points?: unknown }; them?: { week_points?: unknown } }
    | undefined;
  const mine = data?.me?.week_points;
  const theirs = data?.them?.week_points;
  if (data?.final !== true || typeof mine !== 'number' || typeof theirs !== 'number') return null;
  const result = mine === theirs ? 'tied' : mine > theirs ? 'you won' : 'you lost';
  return `Week ${String(data.week)} final: ${result}, ${tenths(mine)} to ${tenths(theirs)}`;
}

// ------------------------------------------------------------------------------------ last night

/** A lineup's nights: the starters, best first, then the starters who didn't play. */
export function starters(players: PlayerNight[]): PlayerNight[] {
  return players
    .filter((player) => player.started === true)
    .sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity));
}

/** He was expected to play and didn't. */
export function satOut(player: PlayerNight): boolean {
  return typeof player.value !== 'number' && typeof player.expected === 'number';
}

const STATS: [key: string, one: string, many: string][] = [
  ['pts', 'point', 'points'],
  ['reb', 'rebound', 'rebounds'],
  ['ast', 'assist', 'assists'],
  ['stl', 'steal', 'steals'],
  ['blk', 'block', 'blocks'],
  ['3pm', 'three', 'threes'],
  ['to', 'turnover', 'turnovers'],
];

/** "29 points, 1 rebound, 4 assists, 9 of 19 shooting": his box score, without the zeros. */
export function statLine(line: PlayerNight['line']): string {
  const stats = line ?? {};
  const parts = STATS.filter(([key]) => stats[key]).map(([key, one, many]) => count(stats[key] ?? 0, one, many));
  if (stats.fga) parts.push(`${stats.fgm ?? 0} of ${stats.fga} shooting`);
  return parts.join(', ');
}

/** The middle of his usual range: his typical game, or what was expected on a screen saved before
 *  that had its own field. Null when he has no range. */
export function usualMiddle(player: PlayerNight): number | null {
  if (typeof player.low !== 'number' || typeof player.high !== 'number') return null;
  return player.usual ?? player.expected ?? null;
}

/** Where his night fell against what he usually does, in a sentence or two. */
export function againstUsual(player: PlayerNight): string {
  if (typeof player.value !== 'number') return satOut(player) ? 'Expected to play, but sat out.' : 'Didn’t play.';
  const { expected, low, high, mark } = player;
  const middle = usualMiddle(player);
  if (typeof expected !== 'number' && middle === null) return 'There was no projection for this game.';
  if (typeof low !== 'number' || typeof high !== 'number') return `Expected ${tenths(expected ?? 0)}.`;
  const place = mark === 'above' ? 'Above his usual range. ' : mark === 'below' ? 'Below his usual range. ' : 'A normal night. ';
  if (typeof expected !== 'number') {
    return `${place}No game was projected for him, but his usual one is ${tenths(middle ?? 0)}, and about half land from ${tenths(low)} to ${tenths(high)}.`;
  }
  return `${place}Expected ${tenths(expected)}, and about half his games land from ${tenths(low)} to ${tenths(high)}.`;
}

/** The scale for the roster's bars: from 0 (or the lowest number) to a little past the highest, and
 *  never narrower than `least`, so a quiet night doesn't look like a big one. */
export function nightScale(players: PlayerNight[], least = 10): (value: number) => number {
  const numbers = players.flatMap((p) => [p.value, p.low, p.high]).filter((n): n is number => typeof n === 'number');
  const low = Math.min(0, ...numbers);
  const high = Math.max(low + least, ...numbers);
  return (value) => 2 + ((value - low) / (high - low)) * 96; // percent, with room for the dot at each end
}

// ------------------------------------------------------------------------------------ roster

/** What to know about one of my players for the rest of the week, one short line each. In a lock-in
 *  league a game is missed by sitting on the bench, not for want of a slot. `listed`: he is listed
 *  out or day to day, so his games aren't sure. */
export function weekNotes(player: RosterPlayer, mode: LeagueScreen['mode'] = 'points', start?: string, listed = false): string[] {
  const on = (status: string) => player.days.filter((day) => day.status === status).map((day) => day.day);
  const notes = [
    ['starts', listed ? 'May play' : 'Plays'],
    ['bench', mode === 'lock_in' ? 'On your bench' : 'No open slot'],
    ['out', 'Not expected'],
    ['no_projection', 'No projection'],
  ].flatMap(([status = '', words]) => (on(status).length > 0 ? [`${words} ${dayList(on(status), start)}`] : []));
  if (player.days.length === 0) notes.push('No games left this week');
  const over = player.over_replacement;
  if (typeof over === 'number' && over < 0) notes.push(`${tenths(-over)} a game below free agents`);
  return notes;
}

/** Last night across the league, in strips. One with nobody in it is left out. */
export function leagueNights(night: LastNight): { title: string; players: PlayerNight[] }[] {
  return [
    { title: 'Top games', players: night.top },
    { title: 'Pickups that hit', players: night.pickups },
    { title: 'Surprises', players: [...night.better, ...night.worse, ...night.sat_out] },
  ].filter((strip) => strip.players.length > 0);
}

// ------------------------------------------------------------------------------------ categories

/** "412" for a count, ".481" for a rate. */
export function categoryValue(value: number, ratio: boolean): string {
  if (ratio) return minus(value.toFixed(3)).replace(/^(−?)0\./, '$1.');
  return Number.isInteger(value) ? minus(value.toLocaleString('en-US')) : tenths(value);
}

/** How many categories stand each way. */
export function record(board: CategoryBoard): Record<CategoryBar['standing'], number> {
  const count = (standing: CategoryBar['standing']) => board.bars.filter((bar) => bar.standing === standing).length;
  return { winning: count('winning'), losing: count('losing'), tied: count('tied') };
}

/** "24 ahead, a clear lead": the gap in words, and what the bar's shade says. */
export function categoryGap(bar: CategoryBar): string {
  if (bar.standing === 'tied') return 'Tied.';
  const gap = categoryValue(Math.abs(bar.mine - bar.theirs), bar.ratio);
  const ahead = bar.standing === 'winning';
  const how = !bar.higher_is_better ? `${gap} ${bar.mine < bar.theirs ? 'fewer' : 'more'}, and fewer is better` : `${gap} ${ahead ? 'ahead' : 'behind'}`;
  const size = Math.abs(bar.lean);
  const feel = size >= 0.7 ? (ahead ? ' A clear lead.' : ' A big gap.') : size < 0.3 ? ' Still close.' : '';
  return `${how}.${feel}`;
}

/** Where a final total sits on the bar both teams share, from 0 to 100, with a little room left at
 *  each end. */
export function endScale(ranges: { low: number; high: number }[]): (value: number) => number {
  const low = Math.min(...ranges.map((range) => range.low));
  const high = Math.max(...ranges.map((range) => range.high));
  const room = Math.max(high - low, 1) * 0.05;
  return (value) => Math.min(100, Math.max(0, ((value - low + room) / (Math.max(high - low, 1) + 2 * room)) * 100));
}
