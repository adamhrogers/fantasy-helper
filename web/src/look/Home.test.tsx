import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { LeagueScreen, LiveUpdate, ReportDocument, ReportsOut } from '../api/types';
import { App } from '../App';
import { agentPick, card, fail, fakeApi, fakeAuth, LEAGUE_A, LEAGUE_B, ME, move, night, ok, pointsScreen, report, reports, seasonView } from '../test-fixtures';

/** 9:00 AM on Thursday 2026-11-05 in New York: the morning `pointsScreen` was built for. */
const THURSDAY = new Date('2026-11-05T14:00:00Z');
const DAY = '2026-11-05';

beforeEach(() => {
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
  vi.useFakeTimers({ toFake: ['Date'], now: THURSDAY });
});

afterEach(() => {
  vi.useRealTimers();
});

const thursday = (league: typeof LEAGUE_A, overrides: Partial<ReportDocument> = {}) => report(league, { for_date: DAY, ...overrides });

/** Opens the app on made-up reports: a points league with a screen, and a lock-in league. */
async function open(overrides: Partial<LeagueScreen> = {}, { doc = {}, out = {} }: { doc?: Partial<ReportDocument>; out?: Partial<ReportsOut> } = {}) {
  const documents = [thursday(LEAGUE_A, { cards: [], screen: pointsScreen(overrides), ...doc }), thursday(LEAGUE_B)];
  const api = fakeApi({ reports: vi.fn(async () => ok({ ...reports(DAY, documents), ...out })) });
  const auth = fakeAuth(true);
  const user = userEvent.setup();
  const { unmount } = render(<App auth={auth} api={api} codeSignIn={false} />);
  await screen.findByRole('heading', { level: 1, name: LEAGUE_A.name });
  return { user, api, auth, unmount };
}

const openMore = async (user: ReturnType<typeof userEvent.setup>, tab?: string) => {
  await user.click(screen.getByRole('button', { name: 'More' }));
  const sheet = screen.getByRole('dialog', { name: 'More' });
  if (tab) await user.click(within(sheet).getByRole('button', { name: tab }));
  return sheet;
};

describe('the top of the screen', () => {
  it('leads with the league’s own name, its type, the week and when today’s games start', async () => {
    await open({}, { out: { games: { day: DAY, games: 9, first_tip_utc: '2026-11-06T00:00:00Z' } } });
    const top = screen.getByRole('banner');
    expect(within(top).getByText('ESPN Points')).toBeInTheDocument();
    expect(within(top).getByText('Week 3, Thu')).toBeInTheDocument();
    expect(within(top).getByText(/^First game 7:00\sPM$/)).toBeInTheDocument();
  });

  it('switches leagues from the menu, and remembers the one last opened', async () => {
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: /Test League A/ }));
    const menu = screen.getByRole('region', { name: 'Leagues and settings' });
    const mine = within(menu).getByRole('button', { name: /Test League A/ });
    expect(mine).toHaveTextContent('150 to 133'); // the points so far
    expect(within(mine).getByRole('img', { name: '1 move to look at' })).toBeInTheDocument();
    await user.click(within(menu).getByRole('button', { name: /Test League B/ }));
    expect(screen.getByRole('heading', { level: 1, name: LEAGUE_B.name })).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Leagues and settings' })).toBeNull();
    expect(window.localStorage.getItem('fh-look-league')).toBe(LEAGUE_B.id);
  });

  it.each([
    ['nothing to do, on a quiet day', {}, DAY, 'Nothing to do'],
    ['something to check, when a part of the report failed', { warnings: ['The engine’s moves couldn’t be worked out today.'] }, DAY, 'Something to check'],
    ['something to check, when the report is old', {}, '2026-11-04', 'Something to check'],
  ])('marks a league without moves as having %s', async (_, overrides, for_date, label) => {
    const { user } = await open({ moves: [], ...overrides }, { out: { for_date } });
    await user.click(screen.getByRole('button', { name: /Test League A/ }));
    const league = within(screen.getByRole('region', { name: 'Leagues and settings' })).getByRole('button', { name: /Test League A/ });
    expect(within(league).getAllByRole('img').map((mark) => mark.getAttribute('aria-label'))).toEqual([label]);
  });

  it('says so on the open league, and in the menu, when another league has no report today', async () => {
    const api = fakeApi({ reports: vi.fn(async () => ok(reports(DAY, [thursday(LEAGUE_A, { cards: [], screen: pointsScreen() })]))) });
    const user = userEvent.setup();
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByText(`No report was built today for ${LEAGUE_B.name}.`)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Test League A/ }));
    const missing = within(screen.getByRole('region', { name: 'Leagues and settings' })).getByRole('button', { name: new RegExp(LEAGUE_B.name) });
    expect(within(missing).getByRole('img', { name: 'Something to check' })).toBeInTheDocument();
  });

  it('marks a league whose screen couldn’t be built', async () => {
    const { user } = await open(); // League B's report has no screen
    await user.click(screen.getByRole('button', { name: /Test League A/ }));
    const league = within(screen.getByRole('region', { name: 'Leagues and settings' })).getByRole('button', { name: new RegExp(LEAGUE_B.name) });
    expect(within(league).getByRole('img', { name: 'Something to check' })).toBeInTheDocument();
    expect(screen.queryByText(/No report was built today/)).toBeNull(); // it has a report
  });

  it('keeps refresh, notifications and sign out at the bottom of the menu', async () => {
    const { user, api, auth } = await open();
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole('button', { name: /Test League A/ }));
    expect(await screen.findByRole('region', { name: 'Notifications' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(api.me).toHaveBeenCalledTimes(2));
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(auth.signOut).toHaveBeenCalled();
  });

  it('starts dark, switches to light on a tap, and remembers it', async () => {
    const { user } = await open();
    expect(document.documentElement).toHaveAttribute('data-look', 'dark');
    await user.click(screen.getByRole('button', { name: 'Switch to light mode' }));
    expect(document.documentElement).toHaveAttribute('data-look', 'light');
    expect(window.localStorage.getItem('fh-look-theme')).toBe('light');
    expect(screen.getByRole('button', { name: 'Switch to dark mode' })).toBeInTheDocument();
  });

  it('works when the phone keeps nothing', async () => {
    const blocked = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage is off');
    });
    await open();
    expect(document.documentElement).toHaveAttribute('data-look', 'dark');
    blocked.mockRestore();
  });
});

describe('the yellow line', () => {
  it('is not there when nothing is wrong', async () => {
    await open();
    expect(screen.queryByRole('button', { name: /totals|report is from/ })).toBeNull();
  });

  it('says what to treat with care, with both numbers a tap away', async () => {
    const line = 'Our totals don’t match ESPN’s, so treat them with care.';
    const mismatch = card({ id: 'daily-mismatch', kind: 'matchup', items: ['Last night (you): ours 257.0, ESPN 259.5'] });
    const { user } = await open({ warnings: [line] }, { doc: { cards: [mismatch] } });
    expect(screen.queryByText(/ours 257.0/)).toBeNull();
    await user.click(screen.getByRole('button', { name: line }));
    expect(screen.getByText('Last night (you): ours 257.0, ESPN 259.5')).toBeInTheDocument();
  });

  it('says when the report is an old one', async () => {
    await open({}, { out: { for_date: '2026-11-04' } });
    expect(screen.getByRole('button', { name: /This report is from Wed, Nov 4\. Today’s hasn’t been built yet\./ })).toBeInTheDocument();
  });

  it('says when a refresh failed, and keeps showing the screen', async () => {
    let calls = 0;
    const user = userEvent.setup();
    const doc = thursday(LEAGUE_A, { screen: pointsScreen() });
    const api = fakeApi({ reports: vi.fn(async () => (++calls === 1 ? ok(reports(DAY, [doc])) : fail('network'))) });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await user.click(await screen.findByRole('button', { name: /Test League A/ }));
    await user.click(await screen.findByRole('button', { name: 'Refresh' }));
    expect(await screen.findByRole('button', { name: /Couldn’t refresh\. Showing what loaded at 9:00\sAM\./ })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Matchup' })).toBeInTheDocument();
  });
});

describe('the matchup', () => {
  it('shows the saved points so far, the projection and the logged chance to win', async () => {
    await open();
    const matchup = screen.getByRole('region', { name: 'Matchup' });
    expect(within(matchup).getByRole('group', { name: 'Points' })).toHaveTextContent('You 150Wed, so farRivals 133');
    expect(within(matchup).getByRole('img', { name: /You: 150 so far, projected 224\. Rivals: 133 so far, projected 211\./ })).toBeInTheDocument();
    expect(within(matchup).getByRole('img', { name: '66% chance to win' })).toBeInTheDocument();
  });

  it('shows another day’s numbers when it is picked', async () => {
    const { user } = await open();
    const points = screen.getByRole('group', { name: 'Points' });
    await user.click(screen.getByRole('button', { name: 'Monday' }));
    expect(points).toHaveTextContent('You 44MonRivals 44');
    await user.click(screen.getByRole('button', { name: 'Thursday' }));
    expect(points).toHaveTextContent('You 187Thu, projectedRivals 172');
  });

  it('has no win bar when no chance was logged', async () => {
    await open({ matchup: { ...pointsScreen().matchup!, win_probability: null } });
    expect(screen.queryByRole('img', { name: /chance to win/ })).toBeNull();
    expect(screen.getByRole('group', { name: 'Points' })).toBeInTheDocument();
  });

  it('says there are no points yet on the first morning, and shows where the week is heading', async () => {
    const totals = pointsScreen().totals!;
    const fresh = totals.teams.map((team) => ({
      ...team,
      points: team.points.map((point, i) => ({ ...point, actual: i === 0 ? 0 : null, projected: i * 30 })),
    })) as typeof totals.teams;
    await open({ totals: { ...totals, teams: fresh } });
    expect(screen.getByText('No points yet this week.')).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Points' })).toHaveTextContent('You 210Sun, projectedRivals 210');
  });

  it('has a day for every day of a matchup longer than a week, with one letter each so they fit', async () => {
    const totals = pointsScreen().totals!;
    const points = Array.from({ length: 15 }, (_, i) => ({ day: `2026-11-${String(i + 1).padStart(2, '0')}`, actual: i === 0 ? 0 : null, projected: i * 30 }));
    await open({ totals: { ...totals, teams: totals.teams.map((team) => ({ ...team, points })) as typeof totals.teams } });
    const days = within(screen.getByRole('group', { name: 'Pick a day' })).getAllByRole('button');
    expect(days.map((day) => day.textContent)).toEqual(['0', ...'MTWTFSSMTWTFSS']);
  });

  it('shows the two projected totals when there is no graph, and one line with no matchup at all', async () => {
    await open({ totals: null });
    expect(screen.getByRole('group', { name: 'Points' })).toHaveTextContent('You 224ProjectedRivals 211');
  });

  it('says so in one line when there is no matchup', async () => {
    await open({ totals: null, matchup: null, opponent: null, games_left: null });
    expect(screen.getByText('No matchup to show this week.')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Games left' })).toBeNull();
  });
});

describe('a league whose calls are on hold', () => {
  it('says there is no forecast, not that there is no matchup', async () => {
    await open({ totals: null, matchup: null, moves: [], warnings: ['Today’s calls are on hold: a reason.'] });
    expect(screen.getByText('No forecast to show today.')).toBeInTheDocument();
    expect(screen.queryByText('No matchup to show this week.')).toBeNull();
  });
});

describe('Carter’s own add', () => {
  const region = () => within(screen.getByRole('region', { name: 'Carter’s own add' }));

  it('shows its pick beside the numbers’, then why, the case against and who it chose from', async () => {
    const { user } = await open({ agent: agentPick() });
    expect(region().getByText('The numbers alone say Volume Player: 92.0 projected points in 4 games.')).toBeInTheDocument();
    await user.click(region().getByRole('button', { name: 'Carter would add Hunch Player, 80.5 projected points in 3 games, medium confidence' }));
    expect(region().getByText('The starter ahead of him is out.')).toBeInTheDocument();
    expect(region().getByText('He plays one game fewer.')).toBeInTheDocument();
    expect(region().getByText(/Carter chose from 12 of the 140 free agents who have played this season: .*Left out: 31 listed out, 2 with no game in those days\. It picked before hearing your takes/)).toBeInTheDocument();
    expect(region().queryByText(/averages 31 minutes/)).toBeNull();
    await user.click(region().getByRole('button', { name: 'Show the facts behind this' }));
    expect(region().getByText('Teammate Starting Player: out (Knee), averages 31 minutes.')).toBeInTheDocument();
  });

  it('says when the numbers agree, when no add is left, and that categories are untested', async () => {
    const both = agentPick().pick;
    const { user } = await open({ agent: agentPick({ numbers: both, points: false, offered: 1, considered: 1, hurt: 0, no_games: 0 }), adds: { allowed: 4, left: 0 } });
    expect(region().getByText('The numbers alone say the same player.')).toBeInTheDocument();
    expect(region().getByText('You have no adds left this week.')).toBeInTheDocument();
    await user.click(region().getByRole('button', { name: /^Carter would add Hunch Player, 80.5 projected category score/ }));
    expect(region().getByText(/Carter chose from 1 free agent who has played this season\. It picked.*hasn’t been tested for categories/)).toBeInTheDocument();
  });

  it('says so when a player in it is listed', async () => {
    const agent = agentPick();
    await open({ agent, listed: { [agent.pick.player_id]: 'day_to_day', [agent.numbers.player_id]: 'day_to_day' } });
    expect(region().getByText('Day to day')).toBeInTheDocument();
    expect(region().getByRole('button', { name: /^Carter would add Hunch Player \(day to day\),/ })).toBeInTheDocument();
    expect(region().getByText(/^The numbers alone say Volume Player \(day to day\):/)).toBeInTheDocument();
  });

  it('is left out of a morning without one', async () => {
    await open({});
    expect(screen.queryByRole('region', { name: 'Carter’s own add' })).toBeNull();
  });
});

describe('the rest of the season', () => {
  const region = () => within(screen.getByRole('region', { name: 'Rest of season' }));

  it('shows who to add and what it is worth, with the numbers and who was left out a tap away', async () => {
    const { user } = await open({ season: seasonView() });
    await user.click(region().getByRole('button', { name: 'Add Breakout Player1, drop Fading Player1, +3.4 points a game. From the engine' }));
    expect(region().getByText('Breakout Player1 is worth 28.6 a game from here on, averaging 25.1.')).toBeInTheDocument();
    expect(region().getByText('His last games, newest last: 21.0, 63.0, 66.0.')).toBeInTheDocument();
    expect(region().getByText(/half the gap.*about 63% of the time/)).toBeInTheDocument();
    expect(region().getByText('Compared 214 free agents who have played this season. Left out: 31 listed out, 40 with too few games, 58 who haven’t played lately.')).toBeInTheDocument();
    expect(region().queryByText(/no adds left/)).toBeNull();
  });

  it('says so when nobody is better, and when there is no add left to use', async () => {
    const { unmount } = await open({ season: seasonView({ moves: [], judged: 1, hurt: 0, few_games: 0, idle: 0 }), adds: { allowed: 4, left: 0 } });
    expect(region().getByText('No free agent is clearly better than anyone you have.')).toBeInTheDocument();
    expect(region().getByText('Compared 1 free agent who has played this season.')).toBeInTheDocument();
    expect(region().queryByText(/no adds left/)).toBeNull();
    unmount();
    await open({ season: seasonView(), adds: { allowed: 4, left: 0 } });
    expect(region().getByText(/no adds left this week/)).toBeInTheDocument();
  });

  it('is left out of a report without it', async () => {
    await open({});
    expect(screen.queryByRole('region', { name: 'Rest of season' })).toBeNull();
  });
});

describe('moves', () => {
  it('labels a day to day player in a move, and says what it means', async () => {
    const first = move(1);
    const { user } = await open({ moves: [first, move(2)], listed: { [first.add.player_id]: 'day_to_day' } });
    const moves = screen.getByRole('region', { name: 'Moves' });
    expect(within(moves).getAllByText('Day to day')).toHaveLength(1);
    const button = within(moves).getByRole('button', { name: /^Add Added Player1 \(day to day\), drop Dropped Player1, / });
    expect(button).toHaveTextContent('Day to day');
    await user.click(button);
    expect(within(moves).getByText('Added Player1 is listed day to day, so he may miss games.')).toBeInTheDocument();
  });

  it('labels a dropped player who is out, and opens a screen saved before the label', async () => {
    const first = move(1);
    const { unmount } = await open({ moves: [first], listed: { [first.drop.player_id]: 'out' } });
    expect(screen.getByRole('button', { name: /drop Dropped Player1 \(out\),/ })).toBeInTheDocument();
    unmount();
    await open({ listed: undefined } as unknown as Partial<LeagueScreen>);
    expect(screen.queryByText('Out')).toBeNull();
  });

  it('shows each saved move’s gain, with the reasons only after a tap', async () => {
    const { user } = await open();
    const moves = screen.getByRole('region', { name: 'Moves' });
    expect(within(moves).getByRole('img', { name: '3 of 4 adds left' })).toBeInTheDocument();
    const pick = within(moves).getByRole('button', { name: 'Add Added Player1, drop Dropped Player1, +12.4 points. Carter’s pick' });
    expect(screen.queryByText('He plays twice more.')).toBeNull();
    await user.click(pick);
    expect(screen.getByText('He plays twice more.')).toBeInTheDocument();
    expect(screen.getByText('His minutes dip.')).toBeInTheDocument();
    expect(screen.getByText('Medium confidence, +2 games in a starting slot.')).toBeInTheDocument();
  });

  it('gives an engine move its logged numbers, and no words of its own', async () => {
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: /Added Player2.*\+4\.1 points\. From the engine/ }));
    expect(screen.getByText('Added Player2 would start Thu and Sat.')).toBeInTheDocument();
    expect(
      screen.getByText('+1 game in a starting slot. Comes out ahead 58% of the time. Counts on the engine’s earlier moves being made first.'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/confidence/)).toBeNull();
  });

  it('says a later pick of Carter’s counts on the ones above it, as its card does', async () => {
    const { user } = await open({ moves: [move(1), move(2)] });
    await user.click(screen.getByRole('button', { name: /Added Player1/ }));
    expect(screen.queryByText(/being made first/)).toBeNull();
    await user.click(screen.getByRole('button', { name: /Added Player2/ }));
    expect(screen.getByText(/Counts on the moves above being made first\.$/)).toBeInTheDocument();
  });

  it('is one short line on a day with none, which doesn’t claim a failed run found nothing', async () => {
    await open({ moves: [] });
    expect(screen.getByText('No moves today.')).toBeInTheDocument();
    cleanup();
    await open({ moves: [], warnings: ['The engine’s moves couldn’t be worked out today.'] });
    expect(screen.getByText('No moves to show today.')).toBeInTheDocument();
  });
});

describe('games left', () => {
  it('shows both teams’ saved counts for each day, and mine with no open slot', async () => {
    await open();
    const games = screen.getByRole('region', { name: 'Games left' });
    expect(games).toHaveTextContent('You 18');
    expect(games).toHaveTextContent('Rivals 15');
    expect(within(games).getByRole('img', { name: 'You fill 8 of 10 slots, Rivals 7' })).toBeInTheDocument();
    expect(within(games).getByRole('img', { name: 'You fill 10 of 10 slots, Rivals 8' })).toBeInTheDocument();
    expect(within(games).getByText(/^\+2/)).toBeInTheDocument();
  });

  it('is one short line when nothing is left', async () => {
    await open({ games_left: { slots: 10, mine: 0, theirs: 0, days: [{ day: '2026-11-08', mine: 0, my_bench: 0, theirs: 0, their_bench: 0 }] } });
    expect(screen.getByText('No games left this week.')).toBeInTheDocument();
  });
});

describe('More', () => {
  it('opens on last night, my team against theirs, with the bench left out of the lineup', async () => {
    const { user } = await open();
    const sheet = await openMore(user);
    const mine = within(sheet).getByRole('region', { name: 'You last night' });
    expect(mine).toHaveTextContent('68.0');
    expect(within(mine).getAllByRole('listitem').map((row) => row.textContent)).toEqual(['MHHigh48.0, above usual', 'MLLow20.0, normal', 'MMMissingSat out']);
    expect(within(mine).getByRole('img', { name: '1 above usual' })).toBeInTheDocument();
    expect(within(sheet).getByRole('region', { name: 'Rivals last night' })).toHaveTextContent('22.5');
  });

  it('says who won, on the morning after a matchup ends', async () => {
    const matchup = card({ id: 'daily-matchup', kind: 'matchup', data: { final: true, week: 2, me: { week_points: 1682 }, them: { week_points: 1651 } } });
    const { user } = await open({}, { doc: { cards: [matchup] } });
    expect(await openMore(user)).toHaveTextContent('Week 2 final: you won, 1,682.0 to 1,651.0');
  });

  it.each([
    ['there were no games', { ...pointsScreen().night!, games: 0 }, 'No NBA games on Wed, Nov 4.'],
    ['the lineups weren’t saved', { ...pointsScreen().night!, lineups_known: false }, 'The lineups from Wed, Nov 4 weren’t saved, so there is no score for the night.'],
    ['the recap failed', null, 'Last night’s recap couldn’t be built.'],
  ])('is one short line when %s', async (_, lastNight, line) => {
    const { user } = await open({ night: lastNight });
    expect(await openMore(user)).toHaveTextContent(line);
  });

  it('lists the roster: last night first, the bench after the starters, then everyone else’s week', async () => {
    const { user } = await open();
    const sheet = await openMore(user, 'Roster');
    const rows = within(sheet).getAllByRole('listitem').map((row) => row.textContent);
    expect(rows).toEqual([
      'MHMine High48.0',
      'MLMine Low20.0',
      'MBMine BenchedBench33.0',
      'MMMine MissingSat outNot expected Thu',
      'MIMine IdlePlays Fri4.2 a game below free agents',
    ]);
    await user.click(within(sheet).getByRole('button', { name: 'Mine High, 48.0, above usual' }));
    expect(within(sheet).getByText('29 points, 1 rebound, 11 of 19 shooting.')).toBeInTheDocument();
    expect(within(sheet).getByText('Plays Thu. No open slot Sat.')).toBeInTheDocument();
  });

  it('labels a rostered player who is listed, whether or not he played last night', async () => {
    const played = pointsScreen().roster.filter((p) => p.name === 'Mine High' || p.name === 'Mine Idle').map((p) => p.player_id);
    const [high = '', idle = ''] = played;
    const { user } = await open({ listed: { [high]: 'day_to_day', [idle]: 'suspended' } });
    const sheet = await openMore(user, 'Roster');
    expect(within(sheet).getByRole('button', { name: 'Mine High (day to day), 48.0, above usual' })).toBeInTheDocument();
    expect(within(sheet).getByText('Mine Idle').closest('li')).toHaveTextContent('SuspendedMay play Fri');
  });

  it('shows the league’s nights, each with its story a tap away', async () => {
    const { user } = await open();
    const sheet = await openMore(user, 'League');
    expect(within(sheet).queryByRole('region', { name: 'Surprises' })).toBeNull(); // nobody in it
    await user.click(within(sheet).getByRole('button', { name: /Pickup/ }));
    expect(within(sheet).getByRole('status')).toHaveTextContent('New Pickup, Third Team');
    expect(within(sheet).getByRole('status')).toHaveTextContent('Added Mon by Third Team.');
  });

  it('shows Carter’s words, and has no Carter tab on a day without them', async () => {
    const { user } = await open();
    const sheet = await openMore(user, 'Carter');
    expect(sheet).toHaveTextContent('You lead and it is close.');
    expect(sheet).toHaveTextContent('A good night.');
  });

  it('hides Carter’s tab on a day without its words', async () => {
    const { user } = await open({ summary: null, recap: null });
    expect(within(await openMore(user)).queryByRole('button', { name: 'Carter' })).toBeNull();
  });

  it('shows any card it has no drawing for, and no such tab when there is none', async () => {
    const { user } = await open({}, { doc: { cards: [card({ id: 'later', kind: 'news', title: 'Something new' })] } });
    expect(await openMore(user, 'Other')).toHaveTextContent('Something new');
  });

  it('closes with the button or Escape, and gives focus back', async () => {
    const { user } = await open();
    const sheet = await openMore(user);
    expect(within(sheet).queryByRole('button', { name: 'Other' })).toBeNull();
    await user.click(within(sheet).getByRole('button', { name: 'Close' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('button', { name: 'More' })).toHaveFocus();
    await openMore(user);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('a refresh while More is open', () => {
  it('closes the sheet and frees the page when the new report has no screen', async () => {
    let screenGone = false;
    const api = fakeApi({ reports: vi.fn(async () => ok(reports(DAY, [thursday(LEAGUE_A, { screen: screenGone ? null : pointsScreen() })]))) });
    const user = userEvent.setup();
    const { container } = render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    await user.click(await screen.findByRole('button', { name: 'More' }));
    expect(container.querySelector('[inert]')).not.toBeNull();
    screenGone = true;
    vi.setSystemTime(THURSDAY.getTime() + 10 * 60_000); // away long enough for the app to reload itself
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    expect(await screen.findByText(/fills in with the next morning report/)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(container.querySelector('[inert]')).toBeNull();
  });
});

describe('on an iPhone, outside the installed app', () => {
  it('says how to install it, until dismissed', async () => {
    const agent = vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1');
    const { user } = await open();
    const help = screen.getByRole('complementary', { name: 'Install on your iPhone' });
    await user.click(within(help).getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('complementary')).toBeNull();
    agent.mockRestore();
  });
});

describe('when there is no screen to draw', () => {
  it('shows the report’s cards, lock buttons included, for a league whose screen couldn’t be built', async () => {
    const lock = card({ id: 'lock-1', kind: 'lock_or_pass', title: 'Lock A Player: 52.0', data: { player_id: night(1, 'A').player_id, game_id: night(2, 'B').player_id } });
    window.localStorage.setItem('fh-look-league', LEAGUE_B.id);
    const api = fakeApi({ reports: vi.fn(async () => ok(reports(DAY, [thursday(LEAGUE_A), thursday(LEAGUE_B, { cards: [lock], screen: pointsScreen({ mode: 'lock_in' }) })]))) });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByText(/This league’s screen couldn’t be built today/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'I locked this' }));
    expect(api.lock).toHaveBeenCalledWith(expect.objectContaining({ league_id: LEAGUE_B.id }));
    expect(screen.queryByRole('button', { name: 'More' })).toBeNull();
  });

  it('shows the report’s cards for a points league whose report was saved before screens were', async () => {
    const api = fakeApi({ reports: vi.fn(async () => ok(reports(DAY, [thursday(LEAGUE_A)]))) });
    render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByText(/fills in with the next morning report/)).toBeInTheDocument();
    expect(screen.getByText('Card for Test League A')).toBeInTheDocument();
  });

  it('says when a league has no report, when none loaded, and when there are no leagues', async () => {
    const api = fakeApi({ reports: vi.fn(async () => ok(reports(DAY, []))) });
    const { unmount } = render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
    expect(await screen.findByText('No report was built for this league for Thu, Nov 5.')).toBeInTheDocument();
    unmount();

    window.localStorage.clear(); // as on a phone that has nothing saved from the open before
    const failing = render(<App auth={fakeAuth(true)} api={fakeApi({ reports: vi.fn(async () => fail('server', 'The server had a problem.')) })} codeSignIn={false} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('The server had a problem.');
    failing.unmount();

    render(<App auth={fakeAuth(true)} api={fakeApi({ me: vi.fn(async () => ok({ ...ME, leagues: [] })), reports: vi.fn(async () => ok(reports(DAY, []))) })} codeSignIn={false} />);
    expect(await screen.findByText('No leagues are set up yet.')).toBeInTheDocument();
  });
});

describe('an update during the day', () => {
  const who = (n: number, name: string) => ({ player_id: `00000000-0000-4000-8000-00000000000${n}`, name, espn_id: null });
  const live: LiveUpdate = {
    at: '2026-11-05T21:16:00Z',
    changes: [
      { ...who(1, 'Tyrell Maxwell'), kind: 'ruled_out', mine: true, at: '2026-11-05T21:16:00Z' },
      { ...who(2, 'Evan Mobleyson'), kind: 'added', mine: false, at: '2026-11-05T18:01:00Z' },
      { ...who(3, 'Donovan Mitchum'), kind: 'dropped', mine: null, at: '2026-11-05T17:46:00Z' },
    ],
    ruled_out: {},
    joined_late: [],
  };

  it('says when, and the newest change; a tap shows them all with their times', async () => {
    const { user } = await open({ live, opponent: 'Rivals' });
    const line = screen.getByRole('button', { name: /^Updated at 4:16\sPM: Tyrell Maxwell is ruled out of a game\s*\+2$/ });
    await user.click(line);
    const all = within(line.parentElement as HTMLElement).getAllByRole('listitem');
    expect(all.map((item) => item.textContent?.replace(/\s/g, ' '))).toEqual([
      'Tyrell Maxwell is ruled out of a game · 4:16 PM',
      'Evan Mobleyson joined Rivals · 1:01 PM',
      'Donovan Mitchum was dropped · 12:46 PM',
    ]);
  });

  it('marks Carter’s words as the morning’s', async () => {
    const { user } = await open({ live, summary: 'Hold tight.' });
    expect(within(await openMore(user, 'Carter')).getByText('Written this morning, before today’s updates.')).toBeInTheDocument();
  });

  it('says nothing when no number changed', async () => {
    const { user } = await open({ live: { ...live, changes: [] }, summary: 'Hold tight.' });
    expect(screen.queryByText(/Updated/)).toBeNull();
    expect(within(await openMore(user, 'Carter')).queryByText(/Written this morning/)).toBeNull();
  });
});
