import type { AuthClient } from './auth/types';
import type { Api, ApiError } from './api/client';
import type {
  Card,
  League,
  LockTarget,
  Me,
  ReportDocument,
  ReportsOut,
  RunningTotals,
} from './api/types';
import { vi } from 'vitest';

export const LEAGUE_A: League = { id: '11111111-1111-4111-8111-111111111111', name: 'Test League A', platform: 'espn', format: 'points' };
export const LEAGUE_B: League = { id: '22222222-2222-4222-8222-222222222222', name: 'Test League B', platform: 'sleeper', format: 'lock_in' };

export const ME: Me = { name: 'Test User', timezone: 'America/New_York', leagues: [LEAGUE_A, LEAGUE_B] };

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
