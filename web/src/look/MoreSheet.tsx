import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { LastNight, LeagueScreen, PlayerNight, ReportDocument, RosterPlayer } from '../api/types';
import { ReportCards } from '../components/ReportCards';
import type { EspnIds } from '../lib/players';
import { formatDay } from '../lib/freshness';
import { weekday } from '../lib/chart';
import type { LockWeek } from '../lib/locks';
import {
  againstUsual,
  usualMiddle,
  lastName,
  leagueNights,
  nightScale,
  otherCards,
  satOut,
  sentence,
  signed,
  starters,
  statLine,
  tenths,
  weekFinal,
  weekNotes,
} from '../lib/screen';
import { DayToDay } from './DayToDay';
import { Face, type Badge } from './Face';
import { GamesLeft } from './GamesLeft';
import { Icon, type IconName } from './icons';

const MARK_WORDS = { above: 'above usual', normal: 'normal', below: 'below usual' } as const;

function badgeOf(player: PlayerNight): Badge | null {
  return typeof player.value === 'number' ? (player.mark ?? null) : satOut(player) ? 'out' : null;
}

/** What stands in for last night's section when there was nothing to show. */
function quietNight(night: LastNight | null | undefined): string | null {
  if (!night) return 'Last night’s recap couldn’t be built.';
  if (night.games === 0) return `No NBA games on ${formatDay(night.day)}.`;
  return null;
}

/** A night's value as its league counts it: points, or in a categories league how far above or below
 *  an average game it was, which only makes sense with its sign. */
function valueIn(mode: LeagueScreen['mode']): (value: number) => string {
  return mode === 'categories' ? signed : tenths;
}

function ValueKey({ mode }: { mode: LeagueScreen['mode'] }) {
  return mode === 'categories' ? <p className="lk-muted">Each number is a player’s night against an average game, which is 0.</p> : null;
}

// ------------------------------------------------------------------------------------ last night

function MarkKey() {
  return (
    <p className="lk-key">
      {(['above', 'normal', 'below'] as const).map((mark) => (
        <span key={mark}>
          <span className={`lk-pill lk-badge-${mark}`}>
            <Icon name={mark} size={11} weight={3.4} />
          </span>
          {mark === 'above' ? 'Above usual' : mark === 'below' ? 'Below usual' : 'Normal'}
        </span>
      ))}
    </p>
  );
}

function TeamNight({ name, side, mode, points, players, espnIds }: { name: string; side: 'me' | 'them'; mode: LeagueScreen['mode']; points: number | null | undefined; players: PlayerNight[]; espnIds: EspnIds }) {
  const lineup = starters(players);
  const show = valueIn(mode);
  return (
    <section className={`lk-team lk-team-${side}`} aria-label={`${name} last night`}>
      <header>
        <h3 className="lk-cut">{name}</h3>
        {/* A categories league has no one number for a night. */}
        {mode !== 'categories' && <b className="lk-team-points">{typeof points === 'number' ? tenths(points) : '–'}</b>}
        <span className="lk-counts">
          {(['above', 'normal', 'below'] as const).map((mark) => {
            const count = lineup.filter((player) => player.mark === mark).length;
            return (
              <span key={mark} role="img" aria-label={`${count} ${MARK_WORDS[mark]}`}>
                <span className={`lk-pill lk-badge-${mark}`}>
                  <Icon name={mark} size={12} weight={3.4} />
                </span>
                {count}
              </span>
            );
          })}
        </span>
      </header>
      {lineup.length === 0 && <p className="lk-quiet">No starters played.</p>}
      <ul>
        {lineup.map((player) => (
          <li key={player.player_id}>
            <Face player={player} espnIds={espnIds} badge={badgeOf(player)} />
            <span className="lk-night-player">
              <span className="lk-cut">{lastName(player.name)}</span>
              {typeof player.value === 'number' ? <b>{show(player.value)}</b> : <b className="lk-out">{satOut(player) ? 'Sat out' : 'Out'}</b>}
              {player.mark && <span className="sr-only">, {MARK_WORDS[player.mark]}</span>}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function NightTab({ screen, report, stale, espnIds }: TabProps) {
  const { night } = screen;
  const quiet = quietNight(night);
  const final = weekFinal(report);
  const opponent = night?.opponent;
  return (
    <>
      {final && <p className="lk-final">{final}</p>}
      {quiet || !night ? (
        <p className="lk-quiet">{quiet}</p>
      ) : !night.lineups_known ? (
        <p className="lk-quiet">The lineups from {formatDay(night.day)} weren’t saved, so there is no score for the night.</p>
      ) : (
        <>
          {stale && <p className="lk-muted">{formatDay(night.day)}</p>}
          <ValueKey mode={screen.mode} />
          {screen.mode === 'lock_in' && <p className="lk-muted">Every starter’s game that night, before locks. Only a locked game counts.</p>}
          <div className="lk-teams">
            <TeamNight name="You" side="me" mode={screen.mode} points={night.my_points} players={night.mine} espnIds={espnIds} />
            {opponent && <TeamNight name={opponent} side="them" mode={screen.mode} points={night.their_points} players={night.theirs} espnIds={espnIds} />}
          </div>
          <MarkKey />
        </>
      )}
    </>
  );
}

// ------------------------------------------------------------------------------------ roster

function NightRow({ player, night, dayToDay, at, show, notes, espnIds }: { player: RosterPlayer; night: PlayerNight; dayToDay: boolean; at: (value: number) => number; show: (value: number) => string; notes: string[]; espnIds: EspnIds }) {
  const [open, setOpen] = useState(false);
  const { value, low, high, mark } = night;
  const middle = usualMiddle(night);
  const bench = night.started === false;
  const stats = statLine(night.line);
  return (
    <li>
      <button
        type="button"
        className="lk-plain lk-roster-row"
        aria-expanded={open}
        aria-label={`${player.name}, ${typeof value === 'number' ? show(value) : 'sat out'}${mark ? `, ${MARK_WORDS[mark]}` : ''}${bench ? ', on the bench' : ''}${dayToDay ? ', day to day' : ''}`}
        onClick={() => setOpen(!open)}
      >
        <Face player={player} espnIds={espnIds} badge={badgeOf(night)} />
        <span className="lk-roster-middle">
          <span className="lk-roster-name">
            <span className="lk-cut">{player.name}</span>
            {bench && <span className="lk-bench">Bench</span>}
            {dayToDay && <DayToDay />}
          </span>
          {typeof value === 'number' && typeof low === 'number' && typeof high === 'number' && middle !== null ? (
            <span className="lk-range">
              <span className="lk-range-usual" style={{ left: `${at(low)}%`, width: `${at(high) - at(low)}%` }} />
              <span className="lk-range-middle" style={{ left: `${at(middle)}%` }} />
              <span className={`lk-range-dot lk-range-${mark ?? 'normal'}`} style={{ left: `${at(value)}%` }} />
            </span>
          ) : (
            <span className="lk-no-range">No usual range for this game</span>
          )}
        </span>
        <b className="lk-roster-value">{typeof value === 'number' ? show(value) : '–'}</b>
      </button>
      {open && (
        <div className="lk-note">
          <p>{againstUsual(night)}</p>
          {stats && <p>{sentence(stats)}</p>}
          <p className="lk-muted">{sentence(notes.join('. '))}</p>
        </div>
      )}
    </li>
  );
}

function RosterTab({ screen, locks, espnIds }: TabProps) {
  // Once he is locked his other games don't count, so they aren't worth a line.
  const locked = new Map((locks?.mine.locked ?? []).map(({ starter, game }) => [starter.player_id, `Locked ${weekday(game.day)}, ${tenths(game.points)}`]));
  const notesOn = (player: RosterPlayer): string[] => {
    const lock = locked.get(player.player_id);
    return lock ? [lock] : weekNotes(player, screen.mode, screen.week_start);
  };
  // One locked since the report was saved has nothing left to lower.
  const dayToDay = (screen.day_to_day ?? []).filter((id) => !locked.has(id));
  const nights = new Map((screen.night?.mine ?? []).map((player) => [player.player_id, player]));
  const played = screen.roster.flatMap((player) => {
    const night = nights.get(player.player_id);
    return night && typeof night.value === 'number' ? [{ player, night, value: night.value }] : [];
  });
  // Last night's starters first, then the bench, each from the best game down.
  played.sort((a, b) => Number(a.night.started === false) - Number(b.night.started === false) || b.value - a.value);
  const rest = screen.roster.filter((player) => !played.some((row) => row.player.player_id === player.player_id));
  const at = nightScale(played.map((row) => row.night), screen.mode === 'categories' ? 4 : 10);
  if (screen.roster.length === 0) return <p className="lk-quiet">Your roster couldn’t be loaded today.</p>;
  return (
    <>
      {played.length > 0 && (
        <>
          <ValueKey mode={screen.mode} />
          <p className="lk-key">
            <span className="lk-range-key" /> His usual range. The dot is last night.
          </p>
          <ul className="lk-roster">
            {played.map((row) => (
              <NightRow key={row.player.player_id} player={row.player} night={row.night} dayToDay={dayToDay.includes(row.player.player_id)} at={at} show={valueIn(screen.mode)} notes={notesOn(row.player)} espnIds={espnIds} />
            ))}
          </ul>
        </>
      )}
      {rest.length > 0 && (
        <ul className={`lk-roster lk-roster-rest${played.length > 0 ? ' lk-ruled' : ''}`}>
          {rest.map((player) => {
            const night = nights.get(player.player_id);
            return (
              <li key={player.player_id}>
                <Face player={player} espnIds={espnIds} size="sm" dim />
                <span className="lk-cut">{player.name}</span>
                <span className="lk-roster-notes">
                  {night && satOut(night) && <b className="lk-out">Sat out</b>}
                  {dayToDay.includes(player.player_id) && <DayToDay />}
                  {notesOn(player).map((note) => (
                    <span key={note}>{note}</span>
                  ))}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}

// ------------------------------------------------------------------------------------ the league

function Strip({ title, players, top, show, espnIds }: { title: string; players: PlayerNight[]; top: boolean; show: (value: number) => string; espnIds: EspnIds }) {
  const [picked, setPicked] = useState<string | null>(null);
  const player = players.find((p) => p.player_id === picked);
  return (
    <section className="lk-strip" aria-label={title}>
      <h2>{title}</h2>
      <ul>
        {players.map((p) => {
          const gap = typeof p.value === 'number' && typeof p.expected === 'number' ? signed(p.value - p.expected) : '';
          return (
            <li key={p.player_id}>
              <button
                type="button"
                className="lk-plain lk-tile"
                aria-pressed={p.player_id === picked}
                onClick={() => setPicked(p.player_id === picked ? null : p.player_id)}
              >
                <Face player={p} espnIds={espnIds} size="lg" badge={top ? 'star' : badgeOf(p)} />
                <span className="lk-cut">{lastName(p.name)}</span>
                <b>{typeof p.value === 'number' ? show(p.value) : 'Out'}</b>
                {gap && <span className="lk-muted">{gap}</span>}
              </button>
            </li>
          );
        })}
      </ul>
      {player && (
        <div className="lk-note" role="status">
          <p>
            <b>{player.name}</b>
            {player.owner && `, ${player.owner}${player.started === false ? ' (on the bench)' : ''}`}
          </p>
          <p>{[statLine(player.line), againstUsual(player)].filter(Boolean).join('. ')}</p>
          {player.added_by && (
            <p className="lk-muted">
              Added{player.added_on ? ` ${weekday(player.added_on)}` : ''} by {player.added_by}.
            </p>
          )}
        </div>
      )}
    </section>
  );
}

function LeagueTab({ screen, espnIds }: TabProps) {
  const { night } = screen;
  const quiet = quietNight(night);
  if (quiet || !night) return <p className="lk-quiet">{quiet}</p>;
  const strips = leagueNights(night);
  if (strips.length === 0) return <p className="lk-quiet">A quiet night: no standouts, pickups or surprises.</p>;
  return (
    <>
      <ValueKey mode={screen.mode} />
      {strips.map((strip) => (
        <Strip key={strip.title} title={strip.title} players={strip.players} top={strip.players === night.top} show={valueIn(screen.mode)} espnIds={espnIds} />
      ))}
    </>
  );
}

// ------------------------------------------------------------------------------------ the rest

function ClaudeTab({ screen }: TabProps) {
  return (
    <div className="lk-claude">
      <span className="lk-claude-icon">
        <Icon name="claude" size={20} weight={2} />
      </span>
      <div>
        {screen.summary && <p className="lk-claude-summary">{screen.summary}</p>}
        {screen.recap && <p className="lk-claude-recap">{screen.recap}</p>}
      </div>
    </div>
  );
}

function GamesTab({ screen }: TabProps) {
  const { games_left: games, week_start: start, opponent, mode } = screen;
  return games ? <GamesLeft games={games} start={start} opponent={opponent ?? 'Opponent'} lockIn={mode === 'lock_in'} /> : null;
}

function OtherTab({ screen, report, espnIds }: TabProps) {
  return <ReportCards report={report} cards={otherCards(report, screen)} espnIds={espnIds} />;
}

interface TabProps {
  screen: LeagueScreen;
  report: ReportDocument;
  /** The report isn't today's, so "last night" needs its date. */
  stale: boolean;
  /** A lock-in league's locks as they stand now. */
  locks: LockWeek | null;
  espnIds: EspnIds;
}

const TABS: { id: string; name: string; icon: IconName; shown?: (props: TabProps) => boolean; view: (props: TabProps) => ReactNode }[] = [
  { id: 'night', name: 'Last night', icon: 'moon', view: NightTab },
  { id: 'roster', name: 'Roster', icon: 'jersey', view: RosterTab },
  { id: 'league', name: 'League', icon: 'star', view: LeagueTab },
  // On a points league's main screen already.
  { id: 'games', name: 'Games', icon: 'games', shown: ({ screen }) => screen.mode !== 'points' && Boolean(screen.games_left), view: GamesTab },
  // Cards this version has no drawing for, so nothing in the report goes missing.
  { id: 'other', name: 'Other', icon: 'cards', shown: ({ report, screen }) => otherCards(report, screen).length > 0, view: OtherTab },
  // Hidden on a day Claude didn't write the report.
  { id: 'claude', name: 'Claude', icon: 'claude', shown: ({ screen }) => Boolean(screen.summary || screen.recap), view: ClaudeTab },
];

/** Everything beyond the main screen, in a sheet over it. The page behind is `inert` meanwhile
 *  (Home sets it), so focus and screen readers stay in here. */
export function MoreSheet({ onClose, ...props }: TabProps & { onClose: () => void }) {
  const [picked, setPicked] = useState('night');
  const sheet = useRef<HTMLDivElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const tabs = TABS.filter((tab) => tab.shown?.(props) ?? true);
  const current = tabs.find((tab) => tab.id === picked) ?? tabs[0];

  useEffect(() => {
    sheet.current?.focus();
    const page = document.body.style;
    const before = page.overflow;
    page.overflow = 'hidden'; // the page behind doesn't scroll under the sheet
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => {
      page.overflow = before;
      document.removeEventListener('keydown', onKey);
    };
  }, [onClose]);

  if (!current) return null;
  const View = current.view;
  return (
    <div className="lk-over">
      <button type="button" className="lk-plain lk-behind" onClick={onClose} tabIndex={-1} aria-hidden="true" />
      <div className="lk-sheet" role="dialog" aria-modal="true" aria-label="More" ref={sheet} tabIndex={-1}>
        <div className="lk-sheet-top">
          <div className="lk-tabs" role="group" aria-label="Sections">
            {tabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                className="lk-plain lk-tab"
                aria-pressed={tab === current}
                onClick={() => {
                  setPicked(tab.id);
                  body.current?.scrollTo?.(0, 0);
                }}
              >
                <Icon name={tab.icon} size={22} weight={2.2} />
                {tab.name}
              </button>
            ))}
          </div>
          <button type="button" className="lk-plain lk-round" onClick={onClose} aria-label="Close">
            <Icon name="close" size={22} />
          </button>
        </div>
        <div className="lk-sheet-body" ref={body}>
          <View key={current.id} {...props} />
        </div>
      </div>
    </div>
  );
}
