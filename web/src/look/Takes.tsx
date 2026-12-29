import { useCallback, useEffect, useRef, useState } from 'react';
import type { Api, ApiError } from '../api/client';
import type { FoundPlayer, Take } from '../api/types';
import { LoadProblem } from '../components/Notices';
import { formatDay, todayIn } from '../lib/freshness';
import { bodyOf, draftFrom, LASTS, NEW_DRAFT, REASON_MAX, sortTakes, SURE, sureWord, untilWhen, type Draft } from '../lib/takes';
import { Face } from './Face';
import { Icon } from './icons';
import { useSheet } from './useSheet';

const WAIT_MS = 250; // after the last letter typed, before asking the server

function PlayerFace({ id, name, espnId }: { id: string; name: string; espnId: string | null }) {
  return <Face player={{ player_id: id, name }} espnIds={espnId ? { [id]: espnId } : {}} />;
}

// ------------------------------------------------------------------------------------ writing one

/** Type part of a name, tap the player. */
function PlayerPicker({ api, onPick }: { api: Api; onPick: (player: FoundPlayer) => void }) {
  const [typed, setTyped] = useState('');
  const [answer, setAnswer] = useState<{ typed: string; players: FoundPlayer[]; error: string | null } | null>(null);
  const name = typed.trim();

  useEffect(() => {
    if (name.length < 2) return;
    let old = false; // an answer to letters that have changed since is dropped
    const timer = setTimeout(() => {
      void api.findPlayers(name).then((result) => {
        if (old) return;
        setAnswer({ typed: name, players: result.ok ? result.data.players : [], error: result.ok ? null : result.error.message });
      });
    }, WAIT_MS);
    return () => {
      old = true;
      clearTimeout(timer);
    };
  }, [api, name]);

  const shown = name.length >= 2 ? answer : null;
  return (
    <div className="lk-field">
      <label className="lk-label">
        Who?
        <input type="search" value={typed} maxLength={60} autoComplete="off" autoCorrect="off" placeholder="Type a name" onChange={(event) => setTyped(event.target.value)} />
      </label>
      <div role="status">
        {shown?.error && <p className="lk-quiet">{shown.error}</p>}
        {shown && !shown.error && shown.typed === name && shown.players.length === 0 && <p className="lk-quiet">No player matches “{name}”.</p>}
      </div>
      {shown && shown.players.length > 0 && (
        <ul className="lk-found">
          {shown.players.map((player) => (
            <li key={player.id}>
              <button type="button" className="lk-plain lk-found-player" onClick={() => onPick(player)}>
                <PlayerFace id={player.id} name={player.name} espnId={player.espn_id} />
                <span className="lk-cut">{player.name}</span>
                <span className="lk-muted">{[player.team ?? 'No team', player.positions.join(', ')].filter(Boolean).join(' · ')}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Choice({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="lk-field" role="group" aria-label={label}>
      <span className="lk-label">{label}</span>
      {children}
    </div>
  );
}

function TakeForm({ api, draft, onChange, onSaved, onCancel }: { api: Api; draft: Draft; onChange: (draft: Draft) => void; onSaved: () => void; onCancel: () => void }) {
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The same take sent again (a lost answer, a second tap) keeps its id, so it is saved once. A take
  // that was changed since gets a new one.
  const sent = useRef({ words: '', id: '' });
  const set = (change: Partial<Draft>) => {
    setProblem(null);
    onChange({ ...draft, ...change });
  };

  async function save() {
    const ready = bodyOf(draft);
    if ('missing' in ready) return setProblem(ready.missing);
    const words = JSON.stringify(ready.body);
    if (sent.current.words !== words) sent.current = { words, id: crypto.randomUUID() };
    setBusy(true);
    setProblem(null);
    const result = await api.saveTake(sent.current.id, ready.body);
    setBusy(false);
    if (result.ok) onSaved();
    else setProblem(result.error.message);
  }

  const { player } = draft;
  return (
    <form
      className="lk-take-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (!busy) void save();
      }}
    >
      {player ? (
        <div className="lk-picked">
          <PlayerFace id={player.id} name={player.name} espnId={player.espn_id} />
          <b className="lk-cut">{player.name}</b>
          {/* A replacement is about the same player (ADR 0013). */}
          {!draft.replaces && (
            <button type="button" className="link" onClick={() => set({ player: null })}>
              Change
            </button>
          )}
        </div>
      ) : (
        <PlayerPicker api={api} onPick={(picked) => set({ player: picked })} />
      )}
      <Choice label="Compared with his projections, he’ll be">
        <div className="lk-choices">
          <button type="button" className="lk-choice lk-choice-up" aria-pressed={draft.direction === 'beat'} onClick={() => set({ direction: 'beat' })}>
            <Icon name="up" /> Better
          </button>
          <button type="button" className="lk-choice lk-choice-down" aria-pressed={draft.direction === 'trail'} onClick={() => set({ direction: 'trail' })}>
            <Icon name="down" /> Worse
          </button>
        </div>
      </Choice>
      <Choice label="For how long?">
        <div className="lk-choices">
          {LASTS.map(({ value, name }) => (
            <button key={name} type="button" className="lk-choice" aria-pressed={draft.lasts === value} onClick={() => set({ lasts: value })}>
              {name}
            </button>
          ))}
        </div>
      </Choice>
      <Choice label="How sure are you?">
        <div className="lk-choices lk-choices-five">
          {SURE.map((word, i) => (
            <button key={word} type="button" className="lk-choice" aria-label={`${i + 1} of 5, ${word}`} aria-pressed={draft.sure === i + 1} onClick={() => set({ sure: i + 1 })}>
              {i + 1}
            </button>
          ))}
        </div>
        <p className="lk-muted">{draft.sure ? sureWord(draft.sure) : '1 is a hunch, 5 is certain'}</p>
      </Choice>
      <label className="lk-label">
        Why?
        <textarea rows={4} value={draft.reason} maxLength={REASON_MAX} placeholder="His minutes went up and he should keep them" onChange={(event) => set({ reason: event.target.value })} />
      </label>
      {problem && (
        <p className="banner banner-stale" role="alert">
          {problem}
        </p>
      )}
      <div className="lk-take-actions">
        <button type="submit" disabled={busy}>
          {busy ? 'Saving…' : 'Save take'}
        </button>
        <button type="button" className="link" onClick={onCancel}>
          Cancel
        </button>
      </div>
      <p className="lk-muted">A saved take keeps its date and can’t be edited or deleted, so it can be graded later. You can change your mind with a new one.</p>
    </form>
  );
}

// ------------------------------------------------------------------------------------ reading them

function TakeRow({ take, timeZone, onChange }: { take: Take; timeZone: string; onChange?: () => void }) {
  const better = take.direction === 'beat';
  const said = `Said ${formatDay(todayIn(timeZone, new Date(take.created_at)))}`;
  return (
    <li className="lk-take" aria-label={`Take on ${take.player_name}`}>
      <div className="lk-take-top">
        <Face player={{ player_id: take.player_id, name: take.player_name }} espnIds={take.espn_id ? { [take.player_id]: take.espn_id } : {}} badge={better ? 'above' : 'below'} />
        <span className="lk-take-who">
          <b>{take.player_name}</b>
          <span className={better ? 'lk-take-up' : 'lk-take-down'}>{better ? 'Better' : 'Worse'} than projected</span>
        </span>
      </div>
      <p className="lk-take-why">{take.text}</p>
      <p className="lk-muted">
        {[untilWhen(take, timeZone), sureWord(take.conviction), said, take.superseded_by_id ? 'You changed your mind' : ''].filter(Boolean).join(' · ')}
      </p>
      {onChange && (
        <button type="button" className="link" aria-label={`Change your mind about ${take.player_name}`} onClick={onChange}>
          Change my mind
        </button>
      )}
    </li>
  );
}

/** The user's takes in every league, over the page: read them, write one, or replace one. */
export function Takes({ api, now, timeZone, draft, onDraft, onClose }: { api: Api; now: Date; timeZone: string; draft: Draft | null; onDraft: (draft: Draft | null) => void; onClose: () => void }) {
  const sheet = useSheet(onClose);
  const [takes, setTakes] = useState<Take[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [older, setOlder] = useState(false);

  const load = useCallback(
    () =>
      api.takes().then((result) => {
        if (result.ok) setTakes(result.data.takes);
        setError(result.ok ? null : result.error);
      }),
    [api],
  );
  useEffect(() => {
    void load();
  }, [load]);

  const { current, earlier } = sortTakes(takes ?? [], now);
  return (
    <div className="lk-over">
      <button type="button" className="lk-plain lk-behind" onClick={onClose} tabIndex={-1} aria-hidden="true" />
      <div className="lk-sheet" role="dialog" aria-modal="true" aria-label="My takes" ref={sheet} tabIndex={-1}>
        <div className="lk-sheet-top lk-sheet-title">
          <h2>{!draft ? 'My takes' : draft.replaces ? 'Change my mind' : 'New take'}</h2>
          <button type="button" className="lk-plain lk-round" onClick={onClose} aria-label="Close">
            <Icon name="close" size={22} />
          </button>
        </div>
        <div className="lk-sheet-body">
          {draft ? (
            <TakeForm
              api={api}
              draft={draft}
              onChange={onDraft}
              onCancel={() => onDraft(null)}
              onSaved={() => {
                onDraft(null);
                void load();
              }}
            />
          ) : (
            <>
              <button type="button" onClick={() => onDraft(NEW_DRAFT)}>
                New take
              </button>
              {error && <LoadProblem error={error} onRetry={() => void load()} />}
              {!takes && !error && <p className="lk-quiet">Loading…</p>}
              {takes && current.length === 0 && <p className="lk-quiet">No takes right now. Say who you think will beat his projections, or fall short, and why.</p>}
              {current.length > 0 && (
                <ul className="lk-takes">
                  {current.map((take) => (
                    <TakeRow key={take.id} take={take} timeZone={timeZone} onChange={() => onDraft(draftFrom(take))} />
                  ))}
                </ul>
              )}
              {earlier.length > 0 && (
                <>
                  <button type="button" className="lk-plain lk-older" aria-expanded={older} onClick={() => setOlder(!older)}>
                    Earlier takes ({earlier.length})
                    <span className="lk-chevron">
                      <Icon name="chevron" />
                    </span>
                  </button>
                  {older && (
                    <ul className="lk-takes">
                      {earlier.map((take) => (
                        <TakeRow key={take.id} take={take} timeZone={timeZone} />
                      ))}
                    </ul>
                  )}
                </>
              )}
              {takes && <p className="lk-muted">Your takes are private and saved for grading. They don’t change the report’s advice yet.</p>}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
