import { useCallback, useEffect, useRef, useState } from 'react';
import type { Api, ApiError, ApiResult } from './api/client';
import type { LockOut, LockTarget, LocksOut, Me, ReportsOut } from './api/types';
import { reportLocks } from './lib/locks';
import { readSaved, save } from './lib/saved';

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
  /** The user's recent locks (null until loaded, or when they couldn't be: the locks the report
   *  knew then stand in, and a tap goes on top of those). */
  locks: LocksOut | null;
  /** Record or undo a tap, and keep what is shown in step with the answer. */
  lock: (target: LockTarget) => Promise<ApiResult<LockOut>>;
  unlock: (target: LockTarget) => Promise<ApiResult<null>>;
  refreshing: boolean;
  /** Whether `daily` came from the server since the app opened, not from the phone's saved copy. */
  current: boolean;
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
  return Promise.all([api.me(), api.reports('daily'), api.locks()]);
}

/** Starts from the copy saved on this phone, if there is one, so the app opens at once. Loads who the
 *  user is, the morning's report and the locks when the app opens, again on request, and again when the
 *  app returns to the foreground after sitting for a few minutes (a phone app is rarely closed). */
export function useDashboard(api: Api): Dashboard {
  const [saved] = useState(readSaved);
  const [me, setMe] = useState<Resource<Me>>(saved ? { data: saved.me, error: null, at: saved.at } : EMPTY);
  const [daily, setDaily] = useState<Resource<ReportsOut>>(saved ? { data: saved.daily, error: null, at: saved.at } : EMPTY);
  const [locks, setLocks] = useState<LocksOut | null>(saved?.locks ?? null);
  const [refreshing, setRefreshing] = useState(true); // the first load starts as the app opens
  const generation = useRef(0);
  const lastLoad = useRef(0);
  // How many taps (lock or undo) have succeeded. A load whose count changed while it was running
  // may have read the locks before a tap: its locks answer is old, and the tap is newer.
  const taps = useRef(0);
  // The saved copy's locks may be days old, so they count only until the server answers.
  const locksAreOld = useRef(saved !== null);

  const keep = useCallback(([meResult, dailyResult, locksResult]: Awaited<ReturnType<typeof fetchAll>>, locksAreCurrent: boolean) => {
    setMe((before) => merge(before, meResult));
    setDaily((before) => merge(before, dailyResult));
    // The locks only decide whether a card shows "Locked": a load that fails keeps what was known.
    // Saved ones don't outlive a new report, though: the locks that report knew are newer.
    if (locksResult.ok && locksAreCurrent) {
      setLocks(locksResult.data);
      locksAreOld.current = false;
    } else if (dailyResult.ok && locksAreCurrent && locksAreOld.current) {
      setLocks(null);
      locksAreOld.current = false;
    }
    // Only a load that fully worked counts as fresh: after a failed one, coming back to the app
    // tries again at once.
    if (meResult.ok && dailyResult.ok) lastLoad.current = Date.now();
    setRefreshing(false);
  }, []);

  /** The locks as the server has them once every tap so far is in: after a tap that landed during a
   *  load, whose own answer may be from before it. */
  const reloadLocks = useCallback(async () => {
    for (let tries = 0; tries < 3; tries += 1) {
      const mine = generation.current;
      const before = taps.current;
      const result = await api.locks();
      if (!result.ok || mine !== generation.current) return;
      if (before === taps.current) {
        setLocks(result.data);
        locksAreOld.current = false;
        return;
      }
    }
  }, [api]);

  const start = useCallback(() => {
    const mine = ++generation.current;
    const tapsAtStart = taps.current;
    void fetchAll(api).then((answers) => {
      // A newer load started: this answer is old. A tap succeeded meanwhile: only its locks are.
      if (mine !== generation.current) return;
      const locksAreCurrent = tapsAtStart === taps.current;
      keep(answers, locksAreCurrent);
      if (!locksAreCurrent && locksAreOld.current) void reloadLocks(); // the tap went on top of saved ones
    });
  }, [api, keep, reloadLocks]);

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

  const current = daily.data !== null && daily.data !== saved?.daily;

  // In an effect, not where the answer arrives: once the person signs out this no longer runs, so a
  // late answer can't put back the copy that signing out deleted.
  useEffect(() => {
    if (current && me.data && daily.data && daily.at && !me.error && !daily.error) {
      save({ me: me.data, daily: daily.data, locks, at: daily.at });
    }
  }, [current, me, daily, locks]);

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

  return { me, daily, locks, lock, unlock, refreshing, current, refresh: reload };
}
