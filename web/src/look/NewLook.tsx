import { useCallback, useEffect, useRef, useState } from 'react';
import type { Api } from '../api/client';
import type { GameDay, League, Me, ReportDocument, ReportsOut } from '../api/types';
import type { LockActions } from '../components/LockControl';
import { LoadProblem } from '../components/Notices';
import { Notifications, type NotificationsProps } from '../components/Notifications';
import { leagueType, ReportCards } from '../components/ReportsView';
import { UpdateBar } from '../components/UpdateBar';
import { formatPoints, weekday } from '../lib/chart';
import { formatDay, formatTime, freshness, todayIn, type Freshness } from '../lib/freshness';
import type { EspnIds } from '../lib/players';
import { movesToDo, pointsScreen } from '../lib/screen';
import type { Resource } from '../useDashboard';
import { LEAGUE_KEY, remember, remembered, useTheme } from './device';
import { GamesLeft } from './GamesLeft';
import { Icon } from './icons';
import { MoreSheet } from './MoreSheet';
import { Moves } from './Moves';
import { WeekGraph } from './WeekGraph';
import './look.css';

export interface NewLookProps {
  api: Api;
  me: Me;
  daily: Resource<ReportsOut>;
  now: Date;
  lockActions: LockActions;
  refreshing: boolean;
  onRefresh: () => void;
  onSignOut: () => void;
  /** Back to the app as it is today. */
  onLeave: () => void;
  push?: Pick<NotificationsProps, 'platform' | 'device'>;
}

interface Entry {
  id: string;
  name: string;
  type: string;
  format: League['format'];
  report: ReportDocument | null;
}

/** The user's leagues, each with its report, and any report whose league isn't in the list, so
 *  nothing the server sent is out of reach. */
function entriesOf(me: Me, reports: ReportsOut | null): Entry[] {
  const found = new Map((reports?.reports ?? []).map((report) => [report.league_id, report]));
  const entries: Entry[] = me.leagues.map((league) => ({
    id: league.id,
    name: league.name,
    type: leagueType(league),
    format: league.format,
    report: found.get(league.id) ?? null,
  }));
  const known = new Set(entries.map((entry) => entry.id));
  for (const [id, report] of found) {
    if (!known.has(id)) entries.push({ id, name: 'League', type: '', format: undefined, report });
  }
  return entries;
}

// ------------------------------------------------------------------------------------ the top

function firstGame(games: GameDay | null | undefined, today: string, timeZone: string): string {
  if (!games || games.day !== today) return '';
  if (games.games === 0) return 'No games today';
  const time = games.first_tip_utc ? formatTime(games.first_tip_utc, timeZone) : '';
  return time && `First game ${time}`;
}

/** One yellow line under the league's name, only when something needs care. A tap shows all of it. */
function Warnings({ lines, report }: { lines: string[]; report: ReportDocument | null }) {
  const [open, setOpen] = useState(false);
  const [first, ...others] = lines;
  if (first === undefined) return null;
  const details = report?.cards.filter((card) => card.id === 'daily-mismatch') ?? [];
  return (
    <div className="lk-warn">
      <button type="button" className="lk-plain" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name="warning" weight={2.2} />
        <span className={open ? '' : 'lk-cut'}>{first}</span>
        {!open && others.length > 0 && <b>+{others.length}</b>}
        <span className="lk-chevron">
          <Icon name="chevron" />
        </span>
      </button>
      {open && (others.length > 0 || details.length > 0) && (
        <ul>
          {others.map((line) => (
            <li key={line}>{line}</li>
          ))}
          {details.flatMap((card) => (card.items ?? []).map((item) => <li key={item}>{item}</li>))}
        </ul>
      )}
    </div>
  );
}

function warningsOf(daily: Resource<ReportsOut>, state: Freshness, report: ReportDocument | null, timeZone: string): string[] {
  const lines: string[] = [];
  if (daily.data && daily.error) {
    lines.push(`Couldn’t refresh. Showing what loaded${daily.at ? ` at ${formatTime(daily.at.toISOString(), timeZone)}` : ' earlier'}.`);
  }
  if (daily.data && state.state === 'empty') lines.push('No report has been built yet.');
  if (state.state === 'stale') lines.push(`This report is from ${formatDay(state.forDate)}. Today’s hasn’t been built yet.`);
  return [...lines, ...(pointsScreen(report)?.warnings ?? [])];
}

function Menu({ entries, current, stale, onPick, onClose, children }: { entries: Entry[]; current: string | undefined; stale: boolean; onPick: (id: string) => void; onClose: () => void; children: React.ReactNode }) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);
  return (
    <>
      <button type="button" className="lk-plain lk-menu-behind" onClick={onClose} tabIndex={-1} aria-hidden="true" />
      <div className="lk-menu" role="region" aria-label="Leagues and settings">
        <ul>
          {entries.map((entry) => {
            const screen = pointsScreen(entry.report);
            const matchup = screen?.matchup;
            const todo = screen ? movesToDo(screen) : null;
            const banked = matchup && typeof matchup.my_banked === 'number' && typeof matchup.their_banked === 'number';
            return (
              <li key={entry.id}>
                <button type="button" className="lk-plain lk-league" aria-current={entry.id === current ? 'true' : undefined} onClick={() => onPick(entry.id)}>
                  <span className="lk-league-name">
                    <b>{entry.name}</b>
                    <span className="lk-muted">{entry.type}</span>
                  </span>
                  {banked && (
                    <span className="lk-league-score">
                      {formatPoints(matchup.my_banked ?? 0)} to {formatPoints(matchup.their_banked ?? 0)}
                    </span>
                  )}
                  {todo !== null && todo > 0 && (
                    <span className="lk-todo" role="img" aria-label={`${todo} ${todo === 1 ? 'move' : 'moves'} to look at`}>
                      {todo}
                    </span>
                  )}
                  {todo === 0 &&
                    // No moves can also mean they couldn't be worked out, or that the report is old.
                    (stale || (screen?.warnings.length ?? 0) > 0 ? (
                      <span className="lk-care" role="img" aria-label="Something to check">
                        <Icon name="warning" weight={2.2} />
                      </span>
                    ) : (
                      <span className="lk-done" role="img" aria-label="Nothing to do">
                        <Icon name="check" />
                      </span>
                    ))}
                </button>
              </li>
            );
          })}
        </ul>
        {children}
      </div>
    </>
  );
}

// ------------------------------------------------------------------------------------ the screen

/** Today's cards, for a league the new screens can't draw yet. */
function CardsMeanwhile({ entry, espnIds, lockActions }: { entry: Entry & { report: ReportDocument }; espnIds: EspnIds; lockActions: LockActions }) {
  return (
    <div className="lk-cards">
      <p className="lk-quiet">
        {(entry.format ?? 'points') === 'points'
          ? 'The new screen fills in with the next morning report. Until then, here are today’s cards.'
          : 'This league’s new screen is still being built. Until then, here are today’s cards.'}
      </p>
      <ReportCards report={entry.report} cards={entry.report.cards} espnIds={espnIds} lockActions={lockActions} />
    </div>
  );
}

/** The redesigned app (the "Combined design" Adam approved on 2026-12-24): one screen per league,
 *  drawn from what the morning run saved with the report. It opens from "Try the new look" while it
 *  is being tried out, and today's app stays the default. */
export function NewLook({ api, me, daily, now, lockActions, refreshing, onRefresh, onSignOut, onLeave, push }: NewLookProps) {
  const [theme, flipTheme] = useTheme();
  const [chosen, setChosen] = useState(() => remembered(LEAGUE_KEY));
  const [menu, setMenu] = useState(false);
  const [more, setMore] = useState(false);
  const moreButton = useRef<HTMLButtonElement>(null);
  const closeMenu = useCallback(() => setMenu(false), []);
  const closeMore = useCallback(() => setMore(false), []);

  // Back to the button that opened the sheet, once the page behind it can take focus again.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (wasOpen.current && !more) moreButton.current?.focus();
    wasOpen.current = more;
  }, [more]);

  const today = todayIn(me.timezone, now);
  const reports = daily.data;
  const entries = entriesOf(me, reports);
  const entry = entries.find((e) => e.id === chosen) ?? entries[0];
  const report = entry?.report ?? null;
  const screen = pointsScreen(report);
  // A refresh can bring a report with nothing for the sheet to show. Close it then, or the page
  // behind it would stay out of reach.
  if (more && !screen) setMore(false);
  const state = freshness(reports?.for_date ?? null, today);
  const espnIds: EspnIds = reports?.espn_ids ?? {};
  const opponent = screen?.opponent ?? 'Opponent';
  const day = reports?.for_date ?? today;
  const first = firstGame(reports?.games, today, me.timezone);

  const pick = (id: string) => {
    setChosen(id);
    remember(LEAGUE_KEY, id);
    setMenu(false);
    window.scrollTo?.(0, 0);
  };

  return (
    <div className="lk">
      <div inert={more}>
        <UpdateBar />
        <header className="lk-top">
          <button type="button" className="lk-plain lk-pick" aria-expanded={menu} onClick={() => setMenu(!menu)}>
            <span className="lk-pick-name">
              <h1 className={(entry?.name.length ?? 0) > 18 ? 'lk-long' : ''}>{entry?.name ?? 'Fantasy Helper'}</h1>
              {entry?.type && <span className="lk-muted">{entry.type}</span>}
            </span>
            <span className="lk-chevron">
              <Icon name="chevron" size={22} weight={2.8} />
            </span>
          </button>
          <p className="lk-date">
            <span>{screen ? `Week ${screen.week}, ${weekday(day)}` : formatDay(day)}</span>
            {first && <span>{first}</span>}
          </p>
          <button type="button" className="lk-plain lk-round" onClick={flipTheme} aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}>
            <Icon name={theme === 'dark' ? 'sun' : 'moon'} size={21} weight={2} />
          </button>
          {menu && (
            <Menu entries={entries} current={entry?.id} stale={state.state !== 'current'} onPick={pick} onClose={closeMenu}>
              <div className="lk-settings">
                <button type="button" className="lk-plain lk-setting" onClick={onRefresh} disabled={refreshing}>
                  <Icon name="refresh" weight={2.2} /> {refreshing ? 'Refreshing…' : 'Refresh'}
                </button>
                <button type="button" className="lk-plain lk-setting" onClick={onLeave}>
                  <Icon name="back" weight={2.2} /> Back to the current look
                </button>
                <button type="button" className="lk-plain lk-setting" onClick={onSignOut}>
                  <Icon name="out" weight={2.2} /> Sign out
                </button>
                <Notifications api={api} {...push} />
                <p className="lk-muted">
                  Signed in as {me.name} · build {__APP_BUILD__}
                </p>
              </div>
            </Menu>
          )}
        </header>
        <Warnings key={entry?.id} lines={warningsOf(daily, state, report, me.timezone)} report={report} />
        <main className="lk-main">
          {!reports ? (
            daily.error ? (
              <LoadProblem error={daily.error} onRetry={onRefresh} />
            ) : (
              <p className="lk-quiet">Loading…</p>
            )
          ) : !entry ? (
            <p className="lk-quiet">No leagues are set up yet.</p>
          ) : !report ? (
            <p className="lk-quiet">No report was built for this league{reports.for_date ? ` for ${formatDay(reports.for_date)}` : ''}.</p>
          ) : !screen ? (
            <CardsMeanwhile entry={{ ...entry, report }} espnIds={espnIds} lockActions={lockActions} />
          ) : (
            // A league's own state (the day picked, the moves opened) starts fresh with each report.
            <div key={report.id} className="lk-screen">
              <WeekGraph screen={screen} />
              <Moves screen={screen} espnIds={espnIds} />
              {screen.games_left && <GamesLeft games={screen.games_left} opponent={opponent} />}
            </div>
          )}
        </main>
        {screen && (
          <div className="lk-bottom">
            <button type="button" className="lk-plain lk-more" ref={moreButton} aria-haspopup="dialog" onClick={() => setMore(true)}>
              <Icon name="more" size={22} weight={3.4} /> More
            </button>
          </div>
        )}
      </div>
      {more && screen && report && <MoreSheet screen={screen} report={report} stale={state.state === 'stale'} espnIds={espnIds} onClose={closeMore} />}
    </div>
  );
}
