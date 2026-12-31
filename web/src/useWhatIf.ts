import { useState } from 'react';
import type { Api, ApiError } from './api/client';
import type { LeagueScreen, LocksOut, MissedGame, Recalculated, ReportDocument } from './api/types';
import { changesKey, toggled } from './lib/whatIf';

export interface WhatIf {
  /** The screen to draw: the morning's, or with the last recalculation's totals, graph, ranges and chance. */
  screen: LeagueScreen;
  /** Something changed that the numbers shown don't count yet. */
  behind: boolean;
  /** The numbers shown are a recalculation, not the morning's. */
  recalculated: boolean;
  /** The chance without the user's changes, from the same numbers as the recalculation. */
  before: number | null;
  /** The players below were loaded for the choices and locks as they are now. */
  fresh: boolean;
  missed: MissedGame[];
  /** Both teams' players with games left; null until the server has been asked once. */
  players: Pick<Recalculated, 'mine' | 'theirs'> | null;
  toggle: (game: MissedGame) => void;
  /** Everyone plays again. Locks stay: those are real. */
  clear: () => void;
  run: () => Promise<void>;
  busy: boolean;
  problem: string | null;
}

interface Asked {
  report: string; // which report all of this is about
  missed: MissedGame[];
  answer: { key: string; data: Recalculated } | null;
  busy: boolean;
  problem: string | null;
}

const nothing = (report: string): Asked => ({ report, missed: [], answer: null, busy: false, problem: null });

function problemOf(error: ApiError): string {
  if (error.status === 404 || error.status === 409) return 'This report can’t be recalculated. The next morning’s will be.';
  return error.message;
}

/** The open league's matchup, asked again with what the user changed (ADR 0064). Home holds it, not
 *  the sheet, so closing the sheet keeps the choices. Nothing is saved: another league, a new
 *  report or an update during the day starts again. Null when this report can't be recalculated. */
export function useWhatIf(api: Api, report: ReportDocument | null, screen: LeagueScreen | null, locks: LocksOut | null): WhatIf | null {
  // New numbers during the day (ADR 0073) keep the report's own id and time.
  const id = report ? `${report.id} ${report.generated_at} ${screen?.live?.at ?? ''}` : '';
  const [state, setState] = useState<Asked>(nothing(id));
  if (!report?.id || !screen?.can_recalculate) return null;
  const { id: reportId, league_id: league } = report;

  const asked = state.report === id ? state : nothing(id);
  // An answer that arrives after the user moved on to another league is dropped.
  const change = (next: (before: Asked) => Asked) => setState((before) => (before.report === id ? next(before) : before));
  const now = changesKey(league, screen, locks, asked.missed);
  const morning = changesKey(league, screen, { locks: reportOnly(league, screen) }, []);
  const answer = now === morning ? null : asked.answer;
  const { data } = answer ?? {};

  const run = async () => {
    if (asked.busy) return;
    setState({ ...asked, busy: true, problem: null });
    const result = await api.recalculate({ report_id: reportId, missed: asked.missed });
    change((before) => ({
      ...before,
      busy: false,
      answer: result.ok ? { key: now, data: result.data } : before.answer,
      problem: result.ok ? null : problemOf(result.error),
    }));
  };

  return {
    screen: data ? { ...screen, matchup: data.after, totals: data.totals ?? null, my_range: data.my_range, their_range: data.their_range, swings: data.swings } : screen,
    behind: now !== morning && answer?.key !== now,
    recalculated: data !== undefined,
    before: data?.before.win_probability ?? null,
    fresh: asked.answer?.key === now,
    missed: asked.missed,
    players: asked.answer?.data ?? null,
    toggle: (game) => setState({ ...asked, missed: toggled(asked.missed, game), problem: null }),
    clear: () => setState({ ...asked, missed: [], problem: null }),
    run,
    busy: asked.busy,
    problem: asked.problem,
  };
}

/** The locks the report itself counted. */
function reportOnly(leagueId: string, screen: LeagueScreen) {
  return [...(screen.locks?.mine ?? []), ...(screen.locks?.theirs ?? [])].flatMap(({ player_id, locked_game_id }) =>
    locked_game_id ? [{ league_id: leagueId, player_id, game_id: locked_game_id, locked_at: '' }] : [],
  );
}
