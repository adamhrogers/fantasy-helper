import { useState } from 'react';
import type { ApiResult } from '../api/client';
import type { Card, LockTarget } from '../api/types';
import type { EspnIds } from '../lib/players';
import { isLocked, type LockActions } from './LockControl';
import { PlayerPhoto } from './PlayerPhoto';

export interface OpponentGame {
  game_id: string;
  day: string;
  points: number;
}

export interface OpponentPlayer {
  player_id: string;
  name: string;
  slot: string;
  games: OpponentGame[];
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

/** The opponent's starters and their played games, read from an opponent-locks card (ADR 0037).
 *  Read defensively: an entry without the ids the taps need is left out, rather than drawn as a
 *  button that can't work. */
export function opponentPlayersOf(card: Card): OpponentPlayer[] {
  if (card.kind !== 'opponent_locks') return [];
  const data: Record<string, unknown> = card.data ?? {};
  const players: unknown = data.players;
  if (!Array.isArray(players)) return [];
  return players.flatMap((raw: unknown): OpponentPlayer[] => {
    if (typeof raw !== 'object' || raw === null) return [];
    const p = raw as Record<string, unknown>;
    const id = text(p.player_id);
    const games = Array.isArray(p.games)
      ? p.games.flatMap((g: unknown): OpponentGame[] => {
          if (typeof g !== 'object' || g === null) return [];
          const game = g as Record<string, unknown>;
          const gameId = text(game.game_id);
          const day = text(game.day);
          if (!gameId || !day || typeof game.points !== 'number') return [];
          return [{ game_id: gameId, day, points: game.points }];
        })
      : [];
    if (!id || games.length === 0) return [];
    return [{ player_id: id, name: text(p.name) ?? 'Player', slot: text(p.slot) ?? '', games }];
  });
}

/** "Mon 25.0": the game's day (a calendar date, so no time zone) and his score in it. */
export function gameLabel(game: OpponentGame): string {
  const day = new Date(`${game.day}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'short', timeZone: 'UTC' });
  return `${day} ${game.points.toFixed(1)}`;
}

/** One opponent starter: a tap per game he played ("he locked this one"). Not tapping means not
 *  known, so there is no "didn't lock" button. Once a game is tapped the others go away, with an
 *  undo, so a starter never has two locks. */
function OpponentRow({
  leagueId,
  player,
  actions,
  espnId,
}: {
  leagueId: string;
  player: OpponentPlayer;
  actions: LockActions;
  espnId: string | undefined;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const target = (game: OpponentGame): LockTarget => ({ league_id: leagueId, player_id: player.player_id, game_id: game.game_id });
  const locked = player.games.find((game) => isLocked(actions.locks, target(game)));

  async function run(action: (t: LockTarget) => Promise<ApiResult<unknown>>, game: OpponentGame) {
    setBusy(true);
    setProblem(null);
    const result = await action(target(game));
    if (!result.ok) setProblem(result.error.message);
    setBusy(false);
  }

  const who = player.slot ? `${player.name} (${player.slot})` : player.name;
  return (
    <li className="opponent-row">
      <span className="player-line">
        <PlayerPhoto player={player} espnId={espnId} />
        {who}
      </span>
      {locked ? (
        <p className="card-locked">
          Locked {gameLabel(locked)}.{' '}
          <button type="button" className="link" disabled={busy} onClick={() => void run(actions.unlock, locked)}>
            Undo
          </button>
        </p>
      ) : (
        <div className="opponent-games" role="group" aria-label={`Which game ${player.name} locked`}>
          {player.games.map((game) => (
            <button key={game.game_id} type="button" disabled={busy} onClick={() => void run(actions.lock, game)}>
              {gameLabel(game)}
            </button>
          ))}
        </div>
      )}
      {problem && (
        <p className="banner banner-stale" role="alert">
          {problem}
        </p>
      )}
    </li>
  );
}

/** The taps under an opponent-locks card: which game each of the opponent's starters locked, once
 *  the user knows it. They go to the same lock list as the user's own (PUT/DELETE /v1/locks). */
export function OpponentLocks({
  card,
  leagueId,
  actions,
  espnIds = {},
}: {
  card: Card;
  leagueId: string;
  actions: LockActions;
  espnIds?: EspnIds;
}) {
  const players = opponentPlayersOf(card);
  if (players.length === 0) return null;
  return (
    <div className="card-actions">
      <p className="card-locked">Tap the game he locked:</p>
      <ul className="opponent-locks">
        {players.map((player) => (
          <OpponentRow key={player.player_id} leagueId={leagueId} player={player} actions={actions} espnId={espnIds[player.player_id]} />
        ))}
      </ul>
    </div>
  );
}
