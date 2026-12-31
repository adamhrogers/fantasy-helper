import { describe, expect, it } from 'vitest';
import { bar, card, categoryScreen, LEAGUE_A, LEAGUE_B, lockScreen, move, night, pointsScreen, report, rostered, seasonMove, seasonView } from '../test-fixtures';
import {
  againstUsual,
  categoryGap,
  categoryValue,
  dayList,
  lastName,
  movesToDo,
  nightScale,
  otherCards,
  percent,
  possessive,
  record,
  screenOf,
  sentence,
  shortName,
  signed,
  starters,
  statLine,
  tenths,
  weekFinal,
  weekNotes,
} from './screen';

describe('numbers', () => {
  it('rounds to one decimal the way the report’s own text does: a tie goes to the even digit', () => {
    expect([48, 37.55, 0.35, -0.04, 1682, -12345.6].map(tenths)).toEqual(['48.0', '37.5', '0.3', '0.0', '1,682.0', '−12,345.6']);
    expect([12.25, 12.75, 0.25, -12.25, -0.75].map(tenths)).toEqual(['12.2', '12.8', '0.2', '−12.2', '−0.8']);
  });

  it('writes a gain with its sign, and a chance as a whole percent', () => {
    expect([18.4, -2, 0].map(signed)).toEqual(['+18.4', '−2.0', '+0.0']);
    expect([0.665, 0.655, 1, 0].map(percent)).toEqual(['66%', '66%', '100%', '0%']);
  });
});

describe('names and days', () => {
  it('shortens a name without losing its suffix or a second last name', () => {
    expect(['Shai Gilgeous-Alexander', 'Jabari Smith Jr.', 'Nene'].map(lastName)).toEqual(['Gilgeous-Alexander', 'Smith Jr.', 'Nene']);
    expect(['Jalen Williams', 'Nene'].map(shortName)).toEqual(['J. Williams', 'Nene']);
  });

  it('ends a sentence once', () => {
    expect(['Drop Jabari Smith Jr.', 'Drop him'].map(sentence)).toEqual(['Drop Jabari Smith Jr.', 'Drop him.']);
  });

  it('lists days as words', () => {
    expect(dayList(['2026-11-05'])).toBe('Thu');
    expect(dayList(['2026-11-05', '2026-11-06', '2026-11-08'])).toBe('Thu, Fri and Sun');
    expect(dayList([])).toBe('');
    // ESPN's All-Star matchup is two weeks, so the second week's days carry their date.
    expect(dayList(['2027-02-17', '2027-02-21', '2027-02-22', '2027-02-25'], '2027-02-15')).toBe('Wed, Sun, Mon 22 and Thu 25');
  });
});

describe('whose', () => {
  it('adds an s only when the name doesn’t end with one', () => {
    expect([possessive('Rivals'), possessive('The Squad')]).toEqual(['Rivals’', 'The Squad’s']);
  });
});

describe('which screen a league gets', () => {
  it.each([['points', pointsScreen()], ['lock-in', lockScreen()], ['categories', categoryScreen()]])('draws a %s league’s screen', (_, screen) => {
    expect(screenOf(report(LEAGUE_A, { screen }))).toBe(screen);
  });

  it('leaves the cards when there is no screen it can draw', () => {
    expect(screenOf(report(LEAGUE_A, { screen: null }))).toBeNull();
    expect(screenOf(report(LEAGUE_A))).toBeNull();
    expect(screenOf(null)).toBeNull();
    expect(screenOf(report(LEAGUE_B, { screen: lockScreen({ locks: null }) }))).toBeNull(); // its lock cards still say what happened
    expect(screenOf(report(LEAGUE_A, { screen: { ...pointsScreen(), mode: 'roto' as 'points' } }))).toBeNull();
  });

  it('counts Claude’s picks as things to do, or the engine’s moves on a day without Claude', () => {
    expect(movesToDo(pointsScreen())).toBe(1);
    expect(movesToDo(pointsScreen({ summary: null, moves: [move(1, { source: 'engine' }), move(2, { source: 'engine' })] }))).toBe(2);
    expect(movesToDo(pointsScreen({ moves: [move(1, { source: 'engine' })] }))).toBe(0); // Claude passed on it
  });
});

describe('cards the screen has no place for', () => {
  const screen = pointsScreen({ warnings: ['Our totals don’t match.'] });
  const known = [
    card({ id: 'ai-summary', kind: 'recap' }),
    card({ id: 'ai-move-0', recommendation_id: move(1).recommendation_id }),
    card({ id: 'engine-plan' }),
    card({ id: 'ai-recap', kind: 'recap' }),
    card({ id: 'daily-matchup', kind: 'matchup' }),
    card({ id: 'daily-mismatch', kind: 'matchup' }),
    card({ id: 'daily-standouts', kind: 'recap' }),
  ];

  it('leaves out every card the screen already shows, and keeps the rest', () => {
    const extra = card({ id: 'something-new', kind: 'news' });
    expect(otherCards(report(LEAGUE_A, { cards: [...known, extra] }), screen)).toEqual([extra]);
  });

  it('keeps a card whose part of the screen is missing', () => {
    const bare = pointsScreen({ moves: [], night: null, summary: null, recap: null, warnings: [] });
    expect(otherCards(report(LEAGUE_A, { cards: known }), bare)).toEqual(known);
  });

  it('keeps a move the screen doesn’t list', () => {
    const other = card({ id: 'ai-move-1', recommendation_id: 'not-on-the-screen' });
    expect(otherCards(report(LEAGUE_A, { cards: [other] }), screen)).toEqual([other]);
    const season = card({ id: 'season-move-0', kind: 'season_move', recommendation_id: seasonMove(1).recommendation_id });
    expect(otherCards(report(LEAGUE_A, { cards: [season] }), pointsScreen({ season: seasonView() }))).toEqual([]);
    expect(otherCards(report(LEAGUE_A, { cards: [season] }), screen)).toEqual([season]);
  });
});

describe('cards in the other kinds of league', () => {
  const calls = lockScreen().locks!.mine.flatMap((starter) => starter.advice?.recommendation_id ?? []);
  const lockCards = [
    ...calls.map((call) => card({ id: `lock-${call}`, kind: 'lock_or_pass', recommendation_id: call })),
    card({ id: 'lock-in-recap', kind: 'recap' }),
    card({ id: 'head-to-head', kind: 'head_to_head' }),
    card({ id: 'opponent-locks', kind: 'opponent_locks' }),
  ];

  it('knows a lock-in screen shows its calls and both teams’ locks', () => {
    expect(calls).toHaveLength(2);
    expect(otherCards(report(LEAGUE_B, { cards: lockCards }), lockScreen())).toEqual([]);
  });

  it('keeps a call the screen doesn’t have, and the opponent’s card when he isn’t on it', () => {
    const extra = card({ id: 'lock-x', kind: 'lock_or_pass', recommendation_id: 'not-on-the-screen' });
    const alone = lockScreen({ locks: { mine: lockScreen().locks!.mine, theirs: [] } });
    expect(otherCards(report(LEAGUE_B, { cards: [...lockCards, extra] }), alone).map((c) => c.id)).toEqual(['opponent-locks', 'lock-x']);
  });

  it('keeps the matchup card of a categories league whose bars are missing: it says why', () => {
    const matchup = card({ id: 'daily-matchup', kind: 'matchup' });
    expect(otherCards(report(LEAGUE_A, { cards: [matchup] }), categoryScreen())).toEqual([]);
    expect(otherCards(report(LEAGUE_A, { cards: [matchup] }), categoryScreen({ categories: null }))).toEqual([matchup]);
  });
});

describe('categories', () => {
  it('writes a count as a whole number and a rate the way a box score does', () => {
    expect([1412, 24, 3.5].map((n) => categoryValue(n, false))).toEqual(['1,412', '24', '3.5']);
    expect([0.4812, 1, 0].map((n) => categoryValue(n, true))).toEqual(['.481', '1.000', '.000']);
  });

  it('counts how many stand each way', () => {
    expect(record(categoryScreen().categories!)).toEqual({ winning: 3, losing: 1, tied: 1 });
  });

  it('says the gap in words, and how clear it is', () => {
    expect(categoryGap(bar('PTS', 412, 388, 0.35))).toBe('24 ahead.');
    expect(categoryGap(bar('AST', 96, 118, -0.85))).toBe('22 behind. A big gap.');
    expect(categoryGap(bar('3PM', 52, 51, 0.1))).toBe('1 ahead. Still close.');
    expect(categoryGap(bar('FG%', 0.481, 0.462, 0.75, { ratio: true }))).toBe('.019 ahead. A clear lead.');
    expect(categoryGap(bar('STL', 24, 24, 0))).toBe('Tied.');
  });

  it('knows when fewer is better', () => {
    expect(categoryGap(bar('TO', 47, 55, 0.5, { higher_is_better: false }))).toBe('8 fewer, and fewer is better.');
    expect(categoryGap(bar('TO', 55, 47, -0.5, { higher_is_better: false }))).toBe('8 more, and fewer is better.');
  });
});

describe('the end of a matchup', () => {
  const matchup = (mine: unknown, theirs: number, final = true) =>
    report(LEAGUE_A, { cards: [card({ id: 'daily-matchup', kind: 'matchup', data: { final, week: 2, me: { week_points: mine as number }, them: { week_points: theirs } } })] });

  it('says who won the week that just ended', () => {
    expect(weekFinal(matchup(1682, 1651.5))).toBe('Week 2 final: you won, 1,682.0 to 1,651.5');
    expect(weekFinal(matchup(1500, 1651.5))).toBe('Week 2 final: you lost, 1,500.0 to 1,651.5');
    expect(weekFinal(matchup(1500, 1500))).toBe('Week 2 final: tied, 1,500.0 to 1,500.0');
  });

  it('says nothing mid-week, or when the week’s points aren’t known', () => {
    expect(weekFinal(matchup(1682, 1651.5, false))).toBeNull();
    expect(weekFinal(matchup(null, 1651.5))).toBeNull();
    expect(weekFinal(report(LEAGUE_A))).toBeNull();
  });
});

describe('last night', () => {
  it('orders the starters by points, with those who didn’t play last, and leaves the bench out', () => {
    expect(starters(pointsScreen().night?.mine ?? []).map((player) => player.name)).toEqual(['Mine High', 'Mine Low', 'Mine Missing']);
  });

  it('says how a night compares with his usual one', () => {
    expect(againstUsual(night(1, 'A', { value: 48, expected: 36.8, low: 28.3, high: 45.3, mark: 'above' }))).toBe(
      'Above his usual range. Expected 36.8, and about half his games land from 28.3 to 45.3.',
    );
    expect(againstUsual(night(1, 'A', { low: null, high: null, mark: null }))).toBe('Expected 28.0.');
    expect(againstUsual(night(1, 'A', { expected: null, low: null, high: null, mark: null }))).toBe('There was no projection for this game.');
    // Played without being expected to: held against his usual game, and says so.
    expect(againstUsual(night(1, 'A', { value: 12, expected: null, usual: 30, low: 22, high: 38, mark: 'below' }))).toBe(
      'Below his usual range. No game was projected for him, but his usual one is 30.0, and about half land from 22.0 to 38.0.',
    );
    expect(againstUsual(night(1, 'A', { value: null, mark: null }))).toBe('Expected to play, but sat out.');
    expect(againstUsual(night(1, 'A', { value: null, expected: null, mark: null }))).toBe('Didn’t play.');
  });

  it('writes a box score without the zeros', () => {
    expect(statLine({ pts: 29, reb: 1, to: 1, fgm: 11, fga: 19 })).toBe('29 points, 1 rebound, 1 turnover, 11 of 19 shooting');
    expect(statLine(undefined)).toBe('');
  });

  it('puts every bar and dot inside the scale', () => {
    const players = [night(1, 'A', { value: -3, low: 4, high: 22 }), night(2, 'B', { value: 61, low: 30, high: 48 })];
    const at = nightScale(players);
    for (const value of [-3, 0, 48, 61]) {
      expect(at(value)).toBeGreaterThanOrEqual(2);
      expect(at(value)).toBeLessThanOrEqual(98);
    }
    expect(Number.isFinite(nightScale([])(0))).toBe(true);
  });
});

describe('the rest of a player’s week', () => {
  it('says when he starts, sits, is out or has no projection', () => {
    const days = [
      { day: '2026-11-05', status: 'starts' },
      { day: '2026-11-06', status: 'bench' },
      { day: '2026-11-07', status: 'out' },
      { day: '2026-11-08', status: 'no_projection' },
    ] as const;
    expect(weekNotes(rostered(1, 'A', { days: [...days] }))).toEqual(['Plays Thu', 'No open slot Fri', 'Not expected Sat', 'No projection Sun']);
    expect(weekNotes(rostered(1, 'A', { days: [...days] }), 'points', undefined, true)[0]).toBe('May play Thu');
  });

  it('says when a free agent would be better, and only then', () => {
    expect(weekNotes(rostered(1, 'A', { over_replacement: -4.2 }))).toEqual(['No games left this week', '4.2 a game below free agents']);
    expect(weekNotes(rostered(1, 'A', { over_replacement: 3 }))).toEqual(['No games left this week']);
  });
});
