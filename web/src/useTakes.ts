import { useCallback, useRef, useState } from 'react';
import type { Api, ApiError } from './api/client';
import type { Take } from './api/types';
import { bodyOf, latestAfter, type Draft } from './lib/takes';

export interface TakesState {
  /** Every take, newest first; null until loaded. */
  takes: Take[] | null;
  error: ApiError | null;
  load: () => Promise<void>;
  /** The take being written, if any. */
  draft: Draft | null;
  setDraft: (draft: Draft | null) => void;
  save: () => Promise<void>;
  saving: boolean;
  /** Why the draft wasn't saved. */
  problem: string | null;
}

/** The user's takes and the one being written. Home holds it, not the sheet, so closing the sheet
 *  loses nothing: not the words typed, not a save that is still running, and not the id a retry needs. */
export function useTakes(api: Api): TakesState {
  const [takes, setTakes] = useState<Take[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [draft, putDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const loads = useRef(0);
  const sent = useRef({ words: '', id: '' });

  const fetchTakes = useCallback(async (): Promise<Take[] | null> => {
    const mine = ++loads.current;
    const result = await api.takes();
    // An answer that was overtaken by a later request may be from before a save.
    if (mine === loads.current) {
      if (result.ok) setTakes(result.data.takes);
      setError(result.ok ? null : result.error);
    }
    return result.ok ? result.data.takes : null;
  }, [api]);
  const load = useCallback(async () => {
    await fetchTakes();
  }, [fetchTakes]);

  const setDraft = useCallback((next: Draft | null) => {
    setProblem(null);
    putDraft(next);
  }, []);

  const save = async () => {
    if (!draft || saving) return;
    const ready = bodyOf(draft);
    if ('missing' in ready) return setProblem(ready.missing);
    // The same take sent again (a lost answer) keeps its id, so it is saved once. A take that was
    // changed since gets a new one.
    const words = JSON.stringify(ready.body);
    if (sent.current.words !== words) sent.current = { words, id: crypto.randomUUID() };
    setSaving(true);
    setProblem(null);
    const result = await api.saveTake(sent.current.id, ready.body);
    if (result.ok) {
      sent.current = { words: '', id: '' }; // the same words later are a new take
      putDraft(null);
      void load();
    } else if (result.error.status === 409 && draft.replaces) {
      // It was replaced on another device, or by a try whose answer was lost.
      const newer = latestAfter((await fetchTakes()) ?? [], draft.replaces);
      if (newer) putDraft({ ...draft, replaces: newer.id });
      setProblem(newer ? `You already changed your mind: “${newer.text}” Save again to replace that one.` : 'This take was already replaced. Cancel and look at the list.');
    } else if (result.error.status === 422 && draft.lasts === null) {
      setProblem('The schedule has no games left this season, so pick 7, 14 or 30 days.');
    } else setProblem(result.error.message);
    setSaving(false);
  };

  return { takes, error, load, draft, setDraft, save, saving, problem };
}
