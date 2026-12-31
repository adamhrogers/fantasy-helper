import { useCallback, useEffect, useRef, useState } from 'react';
import type { Api } from '../api/client';
import type { ChatTake, GameDay, LocksOut, Me, ReportDocument, ReportsOut } from '../api/types';
import type { LockActions } from '../components/LockControl';
import { InstallHelp } from '../components/InstallHelp';
import { LoadProblem } from '../components/Notices';
import { Notifications } from '../components/Notifications';
import { leagueType, ReportCards } from '../components/ReportCards';
import { UpdateBar } from '../components/UpdateBar';
import { formatPoints, weekday } from '../lib/chart';
import { formatDay, formatTime, freshness, todayIn, type Freshness } from '../lib/freshness';
import { locksToDecide, lockWeek } from '../lib/locks';
import { useOpenTime, useOpenTimeText } from '../lib/openTime';
import type { EspnIds } from '../lib/players';
import { movesToDo, record, screenOf, tenths } from '../lib/screen';
import { NEW_DRAFT, started } from '../lib/takes';
import { useChat } from '../useChat';
import type { Resource } from '../useDashboard';
import { useTakes } from '../useTakes';
import { useWhatIf } from '../useWhatIf';
import { usePush, type PushSetup } from '../usePush';
import { AgentPick } from './AgentPick';
import { Categories } from './Categories';
import { Chat } from './Chat';
import { HowItCouldEnd } from './HowItCouldEnd';
import { LEAGUE_KEY, remember, remembered, type Theme } from './device';
import { GamesLeft } from './GamesLeft';
import { Icon } from './icons';
import { Live } from './Live';
import { LockIn } from './LockIn';
import { ListedContext } from './Listed';
import { MoreSheet } from './MoreSheet';
import { Moves } from './Moves';
import { Season } from './Season';
import { Takes } from './Takes';
import { WeekGraph } from './WeekGraph';
import { Chance, WhatIfSheet } from './WhatIf';
import './look.css';

export interface HomeProps {
  api: Api;
  me: Me;
  daily: Resource<ReportsOut>;
  now: Date;
  theme: Theme;
  onFlipTheme: () => void;
  lockActions: LockActions;
  refreshing: boolean;
  /** Whether the report came from the server since the app opened (not the phone's saved copy). */
  current: boolean;
  onRefresh: () => void;
  onSignOut: () => void;
  push?: PushSetup;
}

interface Entry {
  id: string;
  name: string;
  type: string;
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
    report: found.get(league.id) ?? null,
  }));
  const known = new Set(entries.map((entry) => entry.id));
  for (const [id, report] of found) {
    if (!known.has(id)) entries.push({ id, name: 'League', type: '', report });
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

/** "at 6:19 AM", or "on Mon, Nov 16" when that wasn't today (the phone's saved copy can be older). */
function loadedWhen(at: Date | null, timeZone: string, now: Date): string {
  if (!at) return 'earlier';
  const day = todayIn(timeZone, at);
  return day === todayIn(timeZone, now) ? `at ${formatTime(at.toISOString(), timeZone)}` : `on ${formatDay(day)}`;
}

function warningsOf(daily: Resource<ReportsOut>, state: Freshness, entries: Entry[], report: ReportDocument | null, timeZone: string, now: Date, checking: boolean): string[] {
  const lines: string[] = [];
  if (daily.data && daily.error) {
    lines.push(`Couldn’t refresh. Showing what loaded ${loadedWhen(daily.at, timeZone, now)}.`);
  }
  if (daily.data && state.state === 'empty') lines.push('No report has been built yet.');
  if (state.state === 'stale') {
    // After a refresh that failed, nobody knows whether today's was built.
    const from = `This report is from ${formatDay(state.forDate)}.`;
    if (checking) lines.push(`Updating… ${from}`); // first, because the line is cut at the phone's edge
    else lines.push(daily.error ? from : `${from} Today’s hasn’t been built yet.`);
  }
  // One league failing overnight must show whichever league is open: its deadlines don't wait.
  const missing = entries.filter((entry) => !entry.report).map((entry) => entry.name);
  if (state.state === 'current' && report && missing.length > 0) lines.push(`No report was built today for ${missing.join(' or ')}.`);
  return [...lines, ...(screenOf(report)?.warnings ?? [])];
}

interface Glance {
  score: string | null;
  todo: { count: number; what: string } | null; // none: this league gives nothing to act on
}

/** What the menu says about a league: the score so far, and how much there is to do. */
function glance(entry: Entry, locks: LocksOut | null, now: Date): Glance {
  const screen = screenOf(entry.report);
  if (!screen) return { score: null, todo: null };
  const moves = movesToDo(screen);
  const move = { count: moves, what: moves === 1 ? 'move to look at' : 'moves to look at' };
  const week = lockWeek(entry.id, screen, locks, now);
  if (week) {
    const count = locksToDecide(week);
    return {
      score: week.theirs && `${tenths(week.mine.points)} to ${tenths(week.theirs.points)}`,
      todo: { count, what: count === 1 ? 'lock to decide' : 'locks to decide' },
    };
  }
  if (screen.mode === 'categories') {
    const counts = screen.categories && record(screen.categories);
    // The engine has no moves for categories yet, so none is no news, not "nothing to do".
    return { score: counts ? `${counts.winning}-${counts.losing}-${counts.tied}` : null, todo: moves > 0 ? move : null };
  }
  const { my_banked: mine, their_banked: theirs } = screen.matchup ?? {};
  const banked = typeof mine === 'number' && typeof theirs === 'number';
  return { score: banked ? `${formatPoints(mine)} to ${formatPoints(theirs)}` : null, todo: move };
}

function Menu({ entries, current, loaded, stale, locks, now, onPick, onClose, children }: { entries: Entry[]; current: string | undefined; loaded: boolean; stale: boolean; locks: LocksOut | null; now: Date; onPick: (id: string) => void; onClose: () => void; children: React.ReactNode }) {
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
            const { score, todo } = glance(entry, locks, now);
            const screen = screenOf(entry.report);
            // Nothing to do can also mean it couldn't be worked out, or that the report is old. No
            // report, or one with no screen, is always something to check.
            const unsure = stale || (screen?.warnings.length ?? 0) > 0;
            const care = screen ? todo?.count === 0 && unsure : loaded;
            return (
              <li key={entry.id}>
                <button type="button" className="lk-plain lk-league" aria-current={entry.id === current ? 'true' : undefined} onClick={() => onPick(entry.id)}>
                  <span className="lk-league-name">
                    <b>{entry.name}</b>
                    <span className="lk-muted">{entry.type}</span>
                  </span>
                  {score && <span className="lk-league-score">{score}</span>}
                  {todo && todo.count > 0 && (
                    <span className="lk-todo" role="img" aria-label={`${todo.count} ${todo.what}`}>
                      {todo.count}
                    </span>
                  )}
                  {care && (
                    <span className="lk-care" role="img" aria-label="Something to check">
                      <Icon name="warning" weight={2.2} />
                    </span>
                  )}
                  {todo?.count === 0 && !care && (
                    <span className="lk-done" role="img" aria-label="Nothing to do">
                      <Icon name="check" />
                    </span>
                  )}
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

/** The report's cards, when it has no screen this version can draw. The lock buttons come with
 *  them, so a lock can still be recorded that day. */
function CardsMeanwhile({ entry, espnIds, lockActions }: { entry: Entry & { report: ReportDocument }; espnIds: EspnIds; lockActions: LockActions }) {
  return (
    <div className="lk-cards">
      <p className="lk-quiet">
        {entry.report.screen
          ? 'This league’s screen couldn’t be built today, so here is the report as cards.'
          : 'This league’s screen fills in with the next morning report. Until then, here is the report as cards.'}
      </p>
      <ReportCards report={entry.report} cards={entry.report.cards} espnIds={espnIds} lockActions={lockActions} />
    </div>
  );
}

/** The app (the "Combined design" Adam approved on 2026-12-24, ADR 0056): one screen per league,
 *  drawn from what the morning run saved with the report. */
export function Home({ api, me, daily, now, theme, onFlipTheme, lockActions, refreshing, current, onRefresh, onSignOut, push }: HomeProps) {
  const [chosen, setChosen] = useState(() => remembered(LEAGUE_KEY));
  const [menu, setMenu] = useState(false);
  const [more, setMore] = useState(false);
  const [takesOpen, setTakesOpen] = useState(false);
  const [sitting, setSitting] = useState(false); // the sheet that asks who won't play
  const [chatOpen, setChatOpen] = useState(false);
  const takes = useTakes(api); // here, not in the sheet: see useTakes
  const openTime = useOpenTimeText();
  const notifications = usePush(api, push, current); // here, not in the menu: see usePush
  const [installDismissed, setInstallDismissed] = useState(false);
  const moreButton = useRef<HTMLButtonElement>(null);
  const closeMenu = useCallback(() => setMenu(false), []);
  const closeMore = useCallback(() => setMore(false), []);
  const closeTakes = useCallback(() => setTakesOpen(false), []);
  const closeChat = useCallback(() => setChatOpen(false), []);
  const closeSitting = useCallback(() => setSitting(false), []);
  const pickButton = useRef<HTMLButtonElement>(null);
  const chatButton = useRef<HTMLButtonElement>(null);

  // Back to the button that opened the sheet, once the page behind it can take focus again.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (wasOpen.current && !more) moreButton.current?.focus();
    wasOpen.current = more;
  }, [more]);

  const chatWasOpen = useRef(false);
  useEffect(() => {
    if (chatWasOpen.current && !chatOpen && !takesOpen) chatButton.current?.focus();
    chatWasOpen.current = chatOpen;
  }, [chatOpen, takesOpen]);

  const takesWereOpen = useRef(false);
  useEffect(() => {
    if (takesWereOpen.current && !takesOpen) pickButton.current?.focus(); // the menu it was in is closed
    takesWereOpen.current = takesOpen;
  }, [takesOpen]);

  const today = todayIn(me.timezone, now);
  const reports = daily.data;
  const entries = entriesOf(me, reports);
  const entry = entries.find((e) => e.id === chosen) ?? entries[0];
  const report = entry?.report ?? null;
  const screen = screenOf(report);
  useOpenTime(report !== null, current);
  // A refresh can bring a report with nothing for the sheet to show. Close it then, or the page
  // behind it would stay out of reach.
  if (more && !screen) setMore(false);
  // A league that's only in a report can't be asked about.
  const talksAbout = (me.chat && me.leagues.find((league) => league.id === entry?.id)) || null;
  const chat = useChat(api, talksAbout?.id ?? null, chatOpen);
  if (chatOpen && !talksAbout) setChatOpen(false);
  const loadTakes = takes.load;
  useEffect(() => {
    if (chatOpen) void loadTakes(); // so the chat can say which of them is saved already
  }, [chatOpen, loadTakes]);
  const takeFrom = ({ player, text }: ChatTake) => {
    takes.setDraft({ ...NEW_DRAFT, player: { ...player, team: null, positions: [] }, words: text });
    setChatOpen(false);
    setTakesOpen(true);
  };
  const whatIf = useWhatIf(api, report, screen, lockActions.locks);
  if (sitting && !whatIf) setSitting(false);
  const week = entry && screen ? lockWeek(entry.id, screen, lockActions.locks, now) : null;
  const state = freshness(reports?.for_date ?? null, today);
  const espnIds: EspnIds = reports?.espn_ids ?? {};
  const opponent = screen?.opponent ?? 'Opponent';
  const day = reports?.for_date ?? today;
  const first = firstGame(reports?.games, today, me.timezone);

  const chance = whatIf && screen ? <Chance whatIf={whatIf} morning={screen} onOpen={() => setSitting(true)} /> : undefined;

  const pick = (id: string) => {
    setChosen(id);
    remember(LEAGUE_KEY, id);
    setMenu(false);
    window.scrollTo?.(0, 0);
  };

  return (
    <ListedContext value={screen?.listed}>
      <div className="lk">
        <div inert={more || takesOpen || chatOpen || sitting}>
          <UpdateBar />
          <header className="lk-top">
            <button type="button" className="lk-plain lk-pick" ref={pickButton} aria-expanded={menu} onClick={() => setMenu(!menu)}>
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
            <button type="button" className="lk-plain lk-round" onClick={onFlipTheme} aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}>
              <Icon name={theme === 'dark' ? 'sun' : 'moon'} size={21} weight={2} />
            </button>
            {menu && (
              <Menu entries={entries} current={entry?.id} loaded={reports !== null} stale={state.state !== 'current'} locks={lockActions.locks} now={now} onPick={pick} onClose={closeMenu}>
                <div className="lk-settings">
                  <button
                    type="button"
                    className="lk-plain lk-setting"
                    aria-haspopup="dialog"
                    onClick={() => {
                      setMenu(false);
                      setTakesOpen(true);
                    }}
                  >
                    <Icon name="take" weight={2.2} /> My takes
                  </button>
                  <button type="button" className="lk-plain lk-setting" onClick={onRefresh} disabled={refreshing}>
                    <Icon name="refresh" weight={2.2} /> {refreshing ? 'Refreshing…' : 'Refresh'}
                  </button>
                  <button type="button" className="lk-plain lk-setting" onClick={onSignOut}>
                    <Icon name="out" weight={2.2} /> Sign out
                  </button>
                  <Notifications control={notifications} />
                  <p className="lk-muted">
                    {report && `Report built ${formatTime(report.generated_at, me.timezone)} · `}Signed in as {me.name} · build {__APP_BUILD__}
                    {openTime && ` · ${openTime}`}
                  </p>
                </div>
              </Menu>
            )}
          </header>
          <Warnings key={entry?.id} lines={warningsOf(daily, state, entries, report, me.timezone, now, refreshing)} report={report} />
          {screen?.live && <Live key={`live ${entry?.id}`} live={screen.live} opponent={opponent} when={loadedWhen(new Date(screen.live.at), me.timezone, now)} timeZone={me.timezone} />}
          <main className="lk-main">
            {!installDismissed && <InstallHelp onDismiss={() => setInstallDismissed(true)} />}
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
                {week ? (
                  <LockIn screen={whatIf?.screen ?? screen} week={week} leagueId={entry.id} actions={lockActions} espnIds={espnIds} timeZone={me.timezone}>
                    {chance}
                  </LockIn>
                ) : screen.mode === 'categories' ? (
                  <Categories screen={screen} />
                ) : (
                  <WeekGraph screen={whatIf?.screen ?? screen}>{chance}</WeekGraph>
                )}
                <HowItCouldEnd screen={whatIf?.screen ?? screen} opponent={opponent} espnIds={espnIds} />
                {(screen.mode === 'points' || screen.moves.length > 0) && <Moves screen={screen} espnIds={espnIds} />}
                {screen.agent && <AgentPick pick={screen.agent} adds={screen.adds} espnIds={espnIds} />}
                {screen.season && <Season view={screen.season} adds={screen.adds} espnIds={espnIds} />}
                {screen.mode === 'points' && screen.games_left && <GamesLeft games={screen.games_left} start={screen.week_start} opponent={opponent} />}
              </div>
            )}
          </main>
          {(screen || talksAbout) && (
            <div className="lk-bottom">
              {talksAbout && (
                <button type="button" className="lk-plain lk-more" ref={chatButton} aria-haspopup="dialog" onClick={() => setChatOpen(true)}>
                  <Icon name="claude" size={20} weight={2.4} /> Carter
                </button>
              )}
              {screen && (
                <button type="button" className="lk-plain lk-more" ref={moreButton} aria-haspopup="dialog" onClick={() => setMore(true)}>
                  <Icon name="more" size={22} weight={3.4} /> More
                </button>
              )}
            </div>
          )}
        </div>
        {takesOpen && <Takes api={api} state={takes} league={me.leagues.find((league) => league.id === entry?.id) ?? null} now={now} timeZone={me.timezone} onClose={closeTakes} />}
        {chatOpen && talksAbout && (
          <Chat state={chat} league={talksAbout.name} takes={takes.takes} writing={started(takes.draft)} now={now} timeZone={me.timezone} onTake={takeFrom} onClose={closeChat} />
        )}
        {sitting && whatIf && <WhatIfSheet whatIf={whatIf} opponent={opponent} onClose={closeSitting} />}
        {more && screen && report && <MoreSheet screen={screen} report={report} stale={state.state === 'stale'} locks={week} espnIds={espnIds} onClose={closeMore} />}
      </div>
    </ListedContext>
  );
}
