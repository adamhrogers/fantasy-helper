import { useCallback, useEffect, useRef, useState } from 'react';
import type { Api, ApiError, ApiResult } from './api/client';
import type { LockOut, LockTarget, LocksOut, Me, ReportsOut } from './api/types';
import { reportLocks } from './lib/locks';

/** What the screen has for one thing it asked the API for. After a failed refresh the data from
 *  before stays (with the error beside it), so a bad connection never hides a report you could read. */
export interface Resource<T> {
  data: T | null;
  error: ApiError | null;
  /** When `data` was loaded: what a failed refresh says it is still showing. */
  at: Date | null;
}

export interface Dashboard {
  me: Resource<Me>;
  daily: Resource<ReportsOut>;
  weekly: Resource<ReportsOut>;
  /** The user's recent locks (null until loaded, or when they couldn't be: the cards then show
   *  their button and the answer is only known after a tap). */
  locks: LocksOut | null;
  /** Record or undo a tap, and keep what is shown in step with the answer. */
  lock: (target: LockTarget) => Promise<ApiResult<LockOut>>;
  unlock: (target: LockTarget) => Promise<ApiResult<null>>;
  refreshing: boolean;
  refresh: () => void;
}

const EMPTY = { data: null, error: null, at: null };
const STALE_AFTER_MS = 5 * 60_000;

function merge<T>(before: Resource<T>, result: ApiResult<T>): Resource<T> {
  return result.ok
    ? { data: result.data, error: null, at: new Date() }
    : { data: before.data, error: result.error, at: before.at };
}

function withoutTarget(before: LockOut[], target: LockTarget): LockOut[] {
  return before.filter(
    (l) => !(l.league_id === target.league_id && l.player_id === target.player_id && l.game_id === target.game_id),
  );
}

function fetchAll(api: Api) {
  return Promise.all([api.me(), api.reports('daily'), api.reports('weekly'), api.locks()]);
}

/** Loads who the user is and both reports when the app opens, again on request, and again when the
 *  app returns to the foreground after sitting for a few minutes (a phone app is rarely closed). */
export function useDashboard(api: Api): Dashboard {
  const [me, setMe] = useState<Resource<Me>>(EMPTY);
  const [daily, setDaily] = useState<Resource<ReportsOut>>(EMPTY);
  const [weekly, setWeekly] = useState<Resource<ReportsOut>>(EMPTY);
  const [locks, setLocks] = useState<LocksOut | null>(null);
  const [refreshing, setRefreshing] = useState(true); // the first load starts as the app opens
  const generation = useRef(0);
  const lastLoad = useRef(0);
  // How many taps (lock or undo) have succeeded. A load whose count changed while it was running
  // may have read the locks before a tap: its locks answer is old, and the tap is newer.
  const taps = useRef(0);

  const keep = useCallback(([meResult, dailyResult, weeklyResult, locksResult]: Awaited<ReturnType<typeof fetchAll>>, locksAreCurrent: boolean) => {
    setMe((before) => merge(before, meResult));
    setDaily((before) => merge(before, dailyResult));
    setWeekly((before) => merge(before, weeklyResult));
    // The locks only decide whether a card shows "Locked": a load that fails keeps what was known.
    if (locksResult.ok && locksAreCurrent) setLocks(locksResult.data);
    // Only a load that fully worked counts as fresh: after a failed one, coming back to the app
    // tries again at once.
    if ([meResult, dailyResult, weeklyResult].every((result) => result.ok)) lastLoad.current = Date.now();
    setRefreshing(false);
  }, []);

  const start = useCallback(() => {
    const mine = ++generation.current;
    const tapsAtStart = taps.current;
    void fetchAll(api).then((answers) => {
      // A newer load started: this answer is old. A tap succeeded meanwhile: only its locks are.
      if (mine === generation.current) keep(answers, tapsAtStart === taps.current);
    });
  }, [api, keep]);

  const lock = useCallback(
    async (target: LockTarget) => {
      const result = await api.lock(target);
      if (result.ok) {
        taps.current += 1;
        setLocks((before) => ({ locks: [...withoutTarget(before?.locks ?? reportLocks(daily.data), target), result.data] }));
      }
      return result;
    },
    [api, daily.data],
  );

  const unlock = useCallback(
    async (target: LockTarget) => {
      const result = await api.unlock(target);
      if (result.ok) {
        taps.current += 1;
        setLocks((before) => ({ locks: withoutTarget(before?.locks ?? reportLocks(daily.data), target) }));
      }
      return result;
    },
    [api, daily.data],
  );

  const reload = useCallback(() => {
    setRefreshing(true);
    start();
  }, [start]);

  useEffect(() => {
    start();
  }, [start]);

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === 'visible' && Date.now() - lastLoad.current > STALE_AFTER_MS) {
        reload();
      }
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, [reload]);

  return { me, daily, weekly, locks, lock, unlock, refreshing, refresh: reload };
}
