import { useEffect, useState } from 'react';
import type { Api } from '../api/client';
import type { FoundPlayer, Me, PerGame, PlayerNumbers, Take } from '../api/types';
import { LoadProblem } from '../components/Notices';
import { formatDay, todayIn } from '../lib/freshness';
import { draftFrom, LASTS, NEW_DRAFT, sortTakes, SURE, sureWord, untilWhen, WORDS_MAX, type Draft } from '../lib/takes';
import type { TakesState } from '../useTakes';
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

/** The league open behind the sheet: whose scoring the fantasy points are in. */
type OpenLeague = Pick<Me['leagues'][number], 'id' | 'name'>;

const COLUMNS: { stat: keyof PerGame; short: string; long: string }[] = [
  { stat: 'minutes', short: 'MIN', long: 'Minutes' },
  { stat: 'points', short: 'PTS', long: 'Points' },
  { stat: 'rebounds', short: 'REB', long: 'Rebounds' },
  { stat: 'assists', short: 'AST', long: 'Assists' },
  { stat: 'steals', short: 'STL', long: 'Steals' },
  { stat: 'blocks', short: 'BLK', long: 'Blocks' },
  { stat: 'threes', short: '3PM', long: 'Threes made' },
];

const PLUS = {
  espn: ', plus a little of ESPN’s projection',
  stand_in: ', plus a little of ESPN’s lowest projections, because it has none for him',
};

/** His averages so far and what the app expects from here on: what a take about him argues with. */
function Numbers({ api, playerId, league }: { api: Api; playerId: string; league: OpenLeague | null }) {
  const leagueId = league?.id;
  const [answer, setAnswer] = useState<{ playerId: string; numbers: PlayerNumbers | null } | null>(null);
  useEffect(() => {
    let old = false; // another player was picked since
    void api.playerNumbers(playerId, leagueId).then((result) => {
      if (!old) setAnswer({ playerId, numbers: result.ok ? result.data : null });
    });
    return () => {
      old = true;
    };
  }, [api, playerId, leagueId]);

  if (answer?.playerId !== playerId) return <p className="lk-muted">Loading his numbers…</p>;
  if (!answer.numbers) return <p className="lk-muted">His numbers couldn’t be loaded. You can still save a take.</p>;
  const { games, so_far, expected, projection, fantasy_points } = answer.numbers;
  if (!so_far && !expected) return <p className="lk-muted">The app has no numbers for him this season.</p>;
  const row = (name: string, line: PerGame, fantasy: number | null | undefined) => (
    <tr>
      <th scope="row">{name}</th>
      {fantasy_points && <td className="lk-fantasy">{fantasy?.toFixed(1)}</td>}
      {COLUMNS.map(({ stat }) => (
        <td key={stat}>{line[stat].toFixed(1)}</td>
      ))}
    </tr>
  );
  return (
    <div className="lk-field">
      <table className="lk-numbers" aria-label="His numbers a game">
        <thead>
          <tr>
            <td />
            {fantasy_points && (
              <th scope="col">
                <abbr title="Fantasy points">FPTS</abbr>
              </th>
            )}
            {COLUMNS.map(({ stat, short, long }) => (
              <th key={stat} scope="col">
                <abbr title={long}>{short}</abbr>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {so_far && row('So far', so_far, fantasy_points?.so_far)}
          {expected && row('Expected', expected, fantasy_points?.expected)}
        </tbody>
      </table>
      <p className="lk-muted">
        {so_far
          ? `Per game. “So far” is his ${games === 1 ? 'one game' : `${games} games`} this season. “Expected” is the app’s estimate from here: those games, the latest counting most${projection ? PLUS[projection] : ''}.`
          : 'Per game. He hasn’t played this season, so “Expected” is ESPN’s projection.'}
        {fantasy_points && league && ` FPTS is fantasy points in ${league.name}.`}
      </p>
    </div>
  );
}

function Choice({ label, optional = false, children }: { label: string; optional?: boolean; children: React.ReactNode }) {
  return (
    <div className="lk-field" role="group" aria-label={label}>
      <span className="lk-label">
        <span>
          {label}
          {optional && <span className="lk-optional"> Optional</span>}
        </span>
      </span>
      {children}
    </div>
  );
}

function TakeForm({ api, state, draft, league }: { api: Api; state: TakesState; draft: Draft; league: OpenLeague | null }) {
  const { saving, problem } = state;
  const set = (change: Partial<Draft>) => state.setDraft({ ...draft, ...change });
  const { player } = draft;
  return (
    <form
      className="lk-take-form"
      onSubmit={(event) => {
        event.preventDefault();
        void state.save();
      }}
    >
      {/* Nothing changes while it is being saved. */}
      <fieldset className="lk-take-fields" disabled={saving}>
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
      {player && <Numbers api={api} playerId={player.id} league={league} />}
      <label className="lk-label">
        What’s your take?
        <textarea
          rows={5}
          value={draft.words}
          maxLength={WORDS_MAX}
          placeholder="Say it your way: his role, his minutes, who’s out, what you’d do with him"
          onChange={(event) => set({ words: event.target.value })}
        />
      </label>
      <Choice label="For how long?">
        <div className="lk-choices">
          {LASTS.map(({ value, name }) => (
            <button key={name} type="button" className="lk-choice" aria-pressed={draft.lasts === value} onClick={() => set({ lasts: value })}>
              {name}
            </button>
          ))}
        </div>
      </Choice>
      <Choice label="Against “Expected”, he’ll be" optional>
        <div className="lk-choices">
          <button type="button" className="lk-choice lk-choice-up" aria-pressed={draft.direction === 'beat'} onClick={() => set({ direction: draft.direction === 'beat' ? null : 'beat' })}>
            <Icon name="up" /> Better
          </button>
          <button type="button" className="lk-choice lk-choice-down" aria-pressed={draft.direction === 'trail'} onClick={() => set({ direction: draft.direction === 'trail' ? null : 'trail' })}>
            <Icon name="down" /> Worse
          </button>
        </div>
        <p className="lk-muted">Pick one if it fits, so the take can be scored later. Tap it again to clear it.</p>
      </Choice>
      <Choice label="How sure are you?" optional>
        <div className="lk-choices lk-choices-five">
          {SURE.map((word, i) => (
            <button key={word} type="button" className="lk-choice" aria-label={`${i + 1} of 5, ${word}`} aria-pressed={draft.sure === i + 1} onClick={() => set({ sure: draft.sure === i + 1 ? null : i + 1 })}>
              {i + 1}
            </button>
          ))}
        </div>
        <p className="lk-muted">{sureWord(draft.sure) || '1 is a hunch, 5 is certain'}</p>
      </Choice>
      {problem && (
        <p className="banner banner-stale" role="alert">
          {problem}
        </p>
      )}
      <div className="lk-take-actions">
        <button type="submit">{saving ? 'Saving…' : 'Save take'}</button>
        <button type="button" className="link" onClick={() => state.setDraft(null)}>
          Cancel
        </button>
      </div>
      <p className="lk-muted">A saved take keeps its date and can’t be edited or deleted, so it stays an honest record. You can change your mind with a new one.</p>
      </fieldset>
    </form>
  );
}

// ------------------------------------------------------------------------------------ reading them

function TakeRow({ take, timeZone, onChange }: { take: Take; timeZone: string; onChange?: () => void }) {
  const better = take.direction === 'beat';
  const badge = take.direction && (better ? 'above' : 'below');
  const said = `Said ${formatDay(todayIn(timeZone, new Date(take.created_at)))}`;
  return (
    <li className="lk-take" aria-label={`Take on ${take.player_name}`}>
      <div className="lk-take-top">
        <Face player={{ player_id: take.player_id, name: take.player_name }} espnIds={take.espn_id ? { [take.player_id]: take.espn_id } : {}} badge={badge} />
        <span className="lk-take-who">
          <b>{take.player_name}</b>
          {take.direction && <span className={better ? 'lk-take-up' : 'lk-take-down'}>{better ? 'Better' : 'Worse'} than expected</span>}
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
export function Takes({ api, state, league, now, timeZone, onClose }: { api: Api; state: TakesState; league: OpenLeague | null; now: Date; timeZone: string; onClose: () => void }) {
  const sheet = useSheet(onClose);
  const [older, setOlder] = useState(false);
  const { takes, error, load, draft, setDraft } = state;
  useEffect(() => {
    void load(); // each time it opens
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
            <TakeForm api={api} state={state} draft={draft} league={league} />
          ) : (
            <>
              <button type="button" onClick={() => setDraft(NEW_DRAFT)}>
                New take
              </button>
              {error && <LoadProblem error={error} onRetry={() => void load()} />}
              {!takes && !error && <p className="lk-quiet">Loading…</p>}
              {takes && current.length === 0 && <p className="lk-quiet">No takes right now. Pick a player and say what you think, in your own words.</p>}
              {current.length > 0 && (
                <ul className="lk-takes">
                  {current.map((take) => (
                    <TakeRow key={take.id} take={take} timeZone={timeZone} onChange={() => setDraft(draftFrom(take))} />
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
              {takes && <p className="lk-muted">Your takes are private. They don’t change the report’s advice yet.</p>}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
