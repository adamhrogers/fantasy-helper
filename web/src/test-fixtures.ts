import type { AuthClient } from './auth/types';
import type { Api, ApiError } from './api/client';
import type {
  AgentPick,
  Card,
  CategoryBar,
  Chat,
  ChatTurn,
  League,
  LeagueScreen,
  LockStarter,
  LockTarget,
  Me,
  PlayerNight,
  ReportDocument,
  ReportsOut,
  RosterPlayer,
  RunningTotals,
  ScreenMove,
  SeasonMove,
  SeasonView,
  PlayerNumbers,
  Take,
} from './api/types';
import { vi } from 'vitest';

export const LEAGUE_A: League = { id: '11111111-1111-4111-8111-111111111111', name: 'Test League A', platform: 'espn', format: 'points' };
export const LEAGUE_B: League = { id: '22222222-2222-4222-8222-222222222222', name: 'Test League B', platform: 'sleeper', format: 'lock_in' };

export const ME: Me = { name: 'Test User', timezone: 'America/New_York', leagues: [LEAGUE_A, LEAGUE_B], chat: false };

/** 10:00 on 2026-11-16 in New York. */
export const NOW = new Date('2026-11-16T15:00:00Z');

export function card(overrides: Partial<Card> = {}): Card {
  return {
    id: 'card-1',
    kind: 'move',
    title: 'Add a player, drop another',
    body: 'A short body that says what to do.',
    items: [],
    reason: 'Because the numbers say so.',
    ...overrides,
  };
}

export function report(league: League, overrides: Partial<ReportDocument> = {}): ReportDocument {
  return {
    id: `report-${league.id}`,
    user_id: '99999999-9999-4999-8999-999999999999',
    league_id: league.id,
    kind: 'daily',
    for_date: '2026-11-16',
    generated_at: '2026-11-16T11:19:00Z', // 6:19 AM in New York
    cards: [card({ id: `${league.id}-1`, title: `Card for ${league.name}` })],
    engine_only: true,
    ...overrides,
  };
}

export function reports(forDate: string | null, documents: ReportDocument[]): ReportsOut {
  return { for_date: forDate, reports: documents, espn_ids: {} };
}

export const ok = <T,>(data: T) => ({ ok: true as const, data });
export const fail = (kind: ApiError['kind'], message = 'went wrong') => ({
  ok: false as const,
  error: { kind, message },
});

/** The server's public push key: 65 bytes (an uncompressed P-256 point starts with 0x04), URL-safe. */
export const PUSH_KEY = keyText(7);

/** A key in the form the API sends it, made from one number so two keys can differ. */
export function keyText(seed: number): string {
  const bytes = new Uint8Array(65).map((_, i) => (i === 0 ? 4 : (i * seed) % 251));
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

type Replacement = (...args: never[]) => unknown;

/** The API with every call answered; `overrides` replace some (a plain function or a vi.fn). */
export function fakeApi(overrides: Partial<Record<keyof Api, Replacement>> = {}) {
  const replaced = Object.fromEntries(
    Object.entries(overrides).map(([name, replacement]) => [
      name,
      vi.isMockFunction(replacement) ? replacement : vi.fn(replacement),
    ]),
  );
  return {
    me: vi.fn(async () => ok(ME)),
    reports: vi.fn(async () => ok(reports('2026-11-16', [report(LEAGUE_A), report(LEAGUE_B)]))),
    locks: vi.fn(async () => ok({ locks: [] })),
    lock: vi.fn(async (target: LockTarget) => ok({ ...target, locked_at: '2026-11-16T15:00:00Z' })),
    unlock: vi.fn(async () => ok(null)),
    recalculate: vi.fn(async () => fail('server')),
    takes: vi.fn(async () => ok({ takes: [] })),
    saveTake: vi.fn(async () => ok(take(1))),
    findPlayers: vi.fn(async () => ok({ players: [] })),
    playerNumbers: vi.fn(async () => ok(NUMBERS)),
    chat: vi.fn(async () => ok(chat([]))),
    say: vi.fn(async () => fail('server')),
    pushPublicKey: vi.fn(async () => ok({ public_key: PUSH_KEY })),
    saveSubscription: vi.fn(async (body: { endpoint: string }) => ok({ endpoint: body.endpoint })),
    removeSubscription: vi.fn(async () => ok(null)),
    ...replaced,
  } as unknown as Api & {
    me: ReturnType<typeof vi.fn>;
    reports: ReturnType<typeof vi.fn>;
    locks: ReturnType<typeof vi.fn>;
    lock: ReturnType<typeof vi.fn>;
    unlock: ReturnType<typeof vi.fn>;
    recalculate: ReturnType<typeof vi.fn>;
    takes: ReturnType<typeof vi.fn>;
    saveTake: ReturnType<typeof vi.fn>;
    findPlayers: ReturnType<typeof vi.fn>;
    playerNumbers: ReturnType<typeof vi.fn>;
    chat: ReturnType<typeof vi.fn>;
    say: ReturnType<typeof vi.fn>;
    pushPublicKey: ReturnType<typeof vi.fn>;
    saveSubscription: ReturnType<typeof vi.fn>;
    removeSubscription: ReturnType<typeof vi.fn>;
  };
}

export function fakeAuth(signedIn: boolean) {
  let emit: (signedIn: boolean) => void = () => undefined;
  const auth = {
    watch: vi.fn((onChange: (signedIn: boolean) => void) => {
      emit = onChange;
      onChange(signedIn);
      return () => undefined;
    }),
    remembersSignIn: vi.fn(() => signedIn),
    accessToken: vi.fn(async () => 'token'),
    signInWithPassword: vi.fn(async () => ({ ok: true as const })),
    sendCode: vi.fn(async () => ({ ok: true as const })),
    verifyCode: vi.fn(async () => ({ ok: true as const })),
    signOut: vi.fn(async () => undefined),
  };
  return Object.assign(auth as unknown as AuthClient & typeof auth, { emit: (value: boolean) => emit(value) });
}

/** The week of 2026-11-02 (a Monday) built on the Thursday morning: Monday to Wednesday banked,
 *  Thursday to Sunday projected. Every line starts at 0 on the Sunday before. */
export function runningTotals(overrides: Partial<RunningTotals> = {}): RunningTotals {
  const days = ['2026-11-01', '2026-11-02', '2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06', '2026-11-07', '2026-11-08'];
  const line = (name: string, mine: boolean, banked: number[], ahead: number[]) => ({
    name,
    mine,
    points: days.map((day, i) => ({
      day,
      actual: i <= banked.length ? (i === 0 ? 0 : banked[i - 1]) : null,
      projected: i < banked.length ? null : i === banked.length ? (banked[i - 1] ?? 0) : ahead[i - banked.length - 1],
    })),
  });
  return {
    measure: 'points',
    teams: [line('Me', true, [44, 82, 150], [187, 224, 224, 224]), line('Rivals', false, [44, 111, 133], [172, 211, 211, 211])],
    ...overrides,
  };
}

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;

export function night(n: number, name: string, overrides: Partial<PlayerNight> = {}): PlayerNight {
  return { player_id: id(n), name, started: true, slot: 'UTIL', value: 30, expected: 28, low: 20, high: 36, mark: 'normal', line: {}, ...overrides };
}

export const NUMBERS: PlayerNumbers = {
  games: 28,
  so_far: { minutes: 27.4, points: 14.2, rebounds: 7.1, assists: 2.3, steals: 1.2, blocks: 0.9, threes: 0.6 },
  expected: { minutes: 28.9, points: 15.6, rebounds: 7.4, assists: 2.5, steals: 1.1, blocks: 1, threes: 0.7 },
  projection: 'espn',
  fantasy_points: { so_far: 31.4, expected: 33.2 },
};

export function take(n: number, overrides: Partial<Take> = {}): Take {
  return {
    id: id(9000 + n), player_id: id(n), player_name: `Player ${n}`, espn_id: null, direction: 'beat', horizon_days: null, conviction: 4,
    text: 'His minutes went up', created_at: '2026-11-04T15:00:00Z', window_end: '2027-04-11T19:30:00Z', supersedes_id: null, superseded_by_id: null, ...overrides,
  };
}

export const chat = (turns: ChatTurn[], overrides: Partial<Chat> = {}): Chat => ({ turns, today_usd: 0.12, day_limit_usd: 0.75, month_usd: 1.5, month_limit_usd: 15, ...overrides });

/** A message to Carter, answered with an add it had made before reading it. */
export function chatTurn(n: number, overrides: Partial<ChatTurn> = {}): ChatTurn {
  const person = (m: number, name: string) => ({ id: id(m), name, espn_id: null });
  const said = (text: string) => ({ text, facts: [`The fact behind: ${text}`] });
  const call = { does: 'add' as const, words: 'Add Hunch Player, drop Bench Player', player: person(501, 'Hunch Player'), drop: person(502, 'Bench Player') };
  return {
    id: id(9000 + n),
    created_at: '2026-11-16T14:30:00Z',
    message: `Message ${n}`,
    status: 'answered',
    first: { call, confidence: 'medium', view: said('He starts now.'), reasons: [said('More minutes.')], against: said('One good week.') },
    reply: { call, confidence: 'high', answer: said(`Answer ${n}.`), case_for: said('You are right on his role.'), case_against: said('He may cool off.'), changed_because: null, agrees: 'partly', take: null },
    note: null,
    facts: [],
    missing: [],
    ...overrides,
  };
}

export function rostered(n: number, name: string, overrides: Partial<RosterPlayer> = {}): RosterPlayer {
  return { player_id: id(n), name, slot: 'UTIL', days: [], ...overrides };
}

export function move(n: number, overrides: Partial<ScreenMove> = {}): ScreenMove {
  return {
    source: 'claude',
    recommendation_id: id(900 + n),
    add: { player_id: id(500 + n), name: `Added Player${n}` },
    drop: { player_id: id(600 + n), name: `Dropped Player${n}` },
    gain: 12.4,
    games_added: 2,
    add_days: ['2026-11-05', '2026-11-07'],
    why: 'He plays twice more.',
    against: 'His minutes dip.',
    confidence: 'medium',
    ...overrides,
  };
}

/** A points league's screen on the Thursday morning of `runningTotals`, with every part filled. */
export function seasonMove(n: number, overrides: Partial<SeasonMove> = {}): SeasonMove {
  return {
    recommendation_id: id(950 + n),
    add: { player_id: id(520 + n), name: `Breakout Player${n}` },
    drop: { player_id: id(620 + n), name: `Fading Player${n}` },
    gain: 3.4,
    ahead: 0.63,
    add_value: 28.6,
    drop_value: 21.8,
    add_average: 25.1,
    drop_average: 23,
    add_last: [21, 63, 66],
    helps: [],
    costs: [],
    ...overrides,
  };
}

export function agentPick(overrides: Partial<AgentPick> = {}): AgentPick {
  return {
    recommendation_id: id(970),
    pick: { player_id: id(540), name: 'Hunch Player', projected: 80.5, games: 3 },
    numbers: { player_id: id(541), name: 'Volume Player', projected: 92, games: 4 },
    points: true,
    day: '2026-11-05',
    last: '2026-11-11',
    confidence: 'medium',
    reasons: [{ text: 'The starter ahead of him is out.', facts: ['Teammate Starting Player: out (Knee), averages 31 minutes.'] }],
    against: { text: 'He plays one game fewer.', facts: ['Projected fantasy points: 80.5, games: 3.'] },
    offered: 12,
    considered: 140,
    hurt: 31,
    no_games: 2,
    unmatched: 0,
    ...overrides,
  };
}

export function seasonView(overrides: Partial<SeasonView> = {}): SeasonView {
  return { moves: [seasonMove(1)], judged: 214, hurt: 31, few_games: 40, idle: 58, unmatched: 0, ...overrides };
}

export function pointsScreen(overrides: Partial<LeagueScreen> = {}): LeagueScreen {
  return {
    mode: 'points',
    week: 3,
    week_start: '2026-11-02',
    week_end: '2026-11-08',
    opponent: 'Rivals',
    can_recalculate: false,
    matchup: { opponent: 'Rivals', my_points: 224, my_sd: 20, their_points: 211, their_sd: 20, my_banked: 150, their_banked: 133, win_probability: 0.665 },
    my_range: { low: 198.4, high: 249.6 },
    their_range: { low: 185.4, high: 236.6 },
    swings: [],
    totals: runningTotals(),
    games_left: {
      slots: 10,
      mine: 18,
      theirs: 15,
      days: [
        { day: '2026-11-05', mine: 8, my_bench: 0, theirs: 7, their_bench: 0 },
        { day: '2026-11-06', mine: 10, my_bench: 2, theirs: 8, their_bench: 1 },
      ],
    },
    adds: { allowed: 4, left: 3 },
    moves: [move(1), move(2, { source: 'engine', gain: 4.1, games_added: 1, why: null, against: null, confidence: null, ahead: 0.58 })],
    night: {
      day: '2026-11-04',
      games: 9,
      opponent: 'Rivals',
      lineups_known: true,
      my_points: 68,
      their_points: 22.5,
      mine: [
        night(1, 'Mine Low', { value: 20 }),
        night(2, 'Mine High', { value: 48, mark: 'above', line: { pts: 29, reb: 1, fgm: 11, fga: 19 } }),
        night(3, 'Mine Benched', { value: 33, started: false, slot: 'BENCH' }),
        night(4, 'Mine Missing', { value: null, mark: null }),
      ],
      theirs: [night(11, 'Their Only', { value: 22.5, mark: 'below' })],
      top: [night(21, 'Best Game', { value: 71, owner: 'Third Team', line: { pts: 34, ast: 13 } })],
      pickups: [night(22, 'New Pickup', { value: 46, mark: 'above', owner: 'Third Team', added_by: 'Third Team', added_on: '2026-11-02' })],
      better: [],
      worse: [],
      sat_out: [],
    },
    roster: [
      rostered(2, 'Mine High', { days: [{ day: '2026-11-05', status: 'starts' }, { day: '2026-11-07', status: 'bench' }] }),
      rostered(1, 'Mine Low'),
      rostered(3, 'Mine Benched', { slot: 'BENCH' }),
      rostered(4, 'Mine Missing', { days: [{ day: '2026-11-05', status: 'out' }] }),
      rostered(5, 'Mine Idle', { days: [{ day: '2026-11-06', status: 'starts' }], over_replacement: -4.2 }),
    ],
    listed: {},
    warnings: [],
    summary: 'You lead and it is close.',
    recap: 'A good night.',
    ...overrides,
  };
}

/** One starter's lock-in week: `games` is [day of November, points] in order. Game ids say which. */
export function lockStarter(n: number, name: string, games: [day: number, points: number][] = [], overrides: Partial<LockStarter> = {}): LockStarter {
  return {
    player_id: id(n),
    name,
    slot: 'UTIL',
    games: games.map(([day, points]) => ({ game_id: gameId(n, day), day: `2026-11-0${day}`, points })),
    days_left: [],
    ...overrides,
  };
}

export const gameId = (n: number, day: number) => id(n * 1000 + day);

/** A lock-in league's screen on the same Thursday morning: one of mine locked, two to decide, one
 *  with no games left and one who hasn't played; one of theirs locked and one not known. */
export function lockScreen(overrides: Partial<LeagueScreen> = {}): LeagueScreen {
  const advice = (n: number, lock: boolean, score: number, waiting: number) => ({
    recommendation_id: id(700 + n),
    lock,
    score,
    waiting,
    near_tie: Math.abs(score - waiting) < 2,
    ahead: 0.79,
    decide_by: '2026-11-07T00:30:00Z', // 7:30 PM on Friday in New York
    claude: `Claude on ${n}.`,
  });
  return {
    ...pointsScreen({ totals: null, moves: [], adds: null }),
    mode: 'lock_in',
    matchup: { opponent: 'Rivals', my_points: 200, my_sd: 20, their_points: 180, their_sd: 20, win_probability: 0.58 },
    locks: {
      mine: [
        lockStarter(1, 'Mine Low', [[4, 31.5]], { lockable_game_id: gameId(1, 4), days_left: ['2026-11-06', '2026-11-08'], advice: advice(1, false, 31.5, 38.6) }),
        lockStarter(2, 'Mine High', [[2, 20], [4, 46]], { lockable_game_id: gameId(2, 4), days_left: ['2026-11-07'], advice: advice(2, true, 46, 39.8) }),
        lockStarter(3, 'Mine Locked', [[2, 44.5], [4, 12]], { locked_game_id: gameId(3, 2), days_left: ['2026-11-06'] }),
        lockStarter(4, 'Mine Done', [[3, 24.5]], { lockable_game_id: gameId(4, 3) }),
        lockStarter(5, 'Mine Waiting', [], { days_left: ['2026-11-05'] }),
      ],
      theirs: [
        lockStarter(11, 'Their Locked', [[3, 40]], { locked_game_id: gameId(11, 3) }),
        lockStarter(12, 'Their Unknown', [[2, 38], [4, 44.5]]),
        lockStarter(13, 'Their Fresh'),
      ],
    },
    ...overrides,
  };
}

export function bar(name: string, mine: number, theirs: number, lean: number, overrides: Partial<CategoryBar> = {}): CategoryBar {
  return { name, mine, theirs, ratio: false, higher_is_better: true, standing: lean > 0 ? 'winning' : lean < 0 ? 'losing' : 'tied', lean, ...overrides };
}

export function categoryScreen(overrides: Partial<LeagueScreen> = {}): LeagueScreen {
  return {
    ...pointsScreen({ totals: null, moves: [], matchup: null }),
    mode: 'categories',
    categories: {
      week: 3,
      through: '2026-11-04',
      final: false,
      opponent: 'Rivals',
      bars: [
        bar('PTS', 1412, 1388, 0.35),
        bar('AST', 96, 118, -0.85),
        bar('STL', 24, 24, 0),
        bar('FG%', 0.4812, 0.4623, 0.75, { ratio: true }),
        bar('TO', 47, 55, 0.2, { higher_is_better: false }),
      ],
    },
    ...overrides,
  };
}
