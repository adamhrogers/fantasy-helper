import { useState } from 'react';
import type { ApiResult } from '../api/client';
import type { Card, LockTarget, LocksOut } from '../api/types';

/** What a lock-or-pass card sends back when the user says they locked: its player and game, which
 *  the card carries in its data. A card without them (one saved before the button existed, or any
 *  other kind) has no button, rather than a button that can't work. */
export function lockTargetOf(card: Card, leagueId: string): LockTarget | null {
  if (card.kind !== 'lock_or_pass') return null;
  const data: Record<string, unknown> = card.data ?? {};
  const player = data.player_id;
  const game = data.game_id;
  if (typeof player !== 'string' || typeof game !== 'string' || !player || !game) return null;
  return { league_id: leagueId, player_id: player, game_id: game };
}

export function isLocked(locks: LocksOut | null | undefined, target: LockTarget): boolean {
  return (locks?.locks ?? []).some(
    (lock) => lock.league_id === target.league_id && lock.player_id === target.player_id && lock.game_id === target.game_id,
  );
}

export interface LockActions {
  locks: LocksOut | null;
  lock: (target: LockTarget) => Promise<ApiResult<unknown>>;
  unlock: (target: LockTarget) => Promise<ApiResult<unknown>>;
}

/** The one-tap "I locked this" under a lock-or-pass card. Not pressing it means you are still
 *  deciding, so there is no pass button. After a tap the card says it was recorded, with an undo. */
export function LockControl({ target, actions }: { target: LockTarget; actions: LockActions }) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const locked = isLocked(actions.locks, target);

  async function run(action: (target: LockTarget) => Promise<ApiResult<unknown>>) {
    setBusy(true);
    setProblem(null);
    const result = await action(target);
    if (!result.ok) setProblem(result.error.message);
    setBusy(false);
  }

  return (
    <div className="card-actions">
      {locked ? (
        <p className="card-locked">
          Locked. You won&rsquo;t get a card for him again this week.{' '}
          <button type="button" className="link" disabled={busy} onClick={() => void run(actions.unlock)}>
            Undo
          </button>
        </p>
      ) : (
        <button type="button" disabled={busy} onClick={() => void run(actions.lock)}>
          {busy ? 'Saving…' : 'I locked this'}
        </button>
      )}
      {problem && (
        <p className="banner banner-stale" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}
