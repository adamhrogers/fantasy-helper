import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { LeagueScreen, LockTarget, LocksOut } from '../api/types';
import { App } from '../App';
import { card, categoryScreen, fail, fakeApi, fakeAuth, gameId, LEAGUE_A, LEAGUE_B, lockScreen, lockStarter, ME, move, night, ok, report, reports, seasonMove, seasonView } from '../test-fixtures';

// The lock-in and categories leagues, through the whole app: the taps go through the
// same dashboard state as the cards'.

const DAY = '2026-11-05'; // a Thursday
const CATS = { ...LEAGUE_A, name: 'Test Cats', format: 'categories' as const };

beforeEach(() => {
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
  vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-11-05T14:00:00Z') });
});

afterEach(() => {
  vi.useRealTimers();
});

const saved = (...list: [n: number, day: number][]): LocksOut => ({
  locks: list.map(([n, day]) => ({ league_id: LEAGUE_B.id, player_id: lockStarter(n, '').player_id, game_id: gameId(n, day), locked_at: '2026-11-04T10:00:00Z' })),
});

async function open(league: typeof LEAGUE_A, made: LeagueScreen, overrides: Parameters<typeof fakeApi>[0] = {}, cards = [card({ id: 'ai-summary', kind: 'recap' })]) {
  const api = fakeApi({
    me: vi.fn(async () => ok({ ...ME, leagues: [league] })),
    reports: vi.fn(async () => ok(reports(DAY, [report(league, { for_date: DAY, cards, screen: made })]))),
    locks: vi.fn(async () => ok(saved([3, 2], [11, 3]))),
    ...overrides,
  });
  const user = userEvent.setup();
  render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
  await screen.findByRole('heading', { level: 1, name: league.name });
  return { user, api };
}

const region = (name: string) => screen.getByRole('region', { name });
const names = (section: string) =>
  within(region(section))
    .getAllByRole('button', { name: /^(?!I locked)/ })
    .map((button) => button.getAttribute('aria-label'));

describe('the rest of season adds', () => {
  it('are in a lock-in league too', async () => {
    await open(LEAGUE_B, lockScreen({ season: seasonView() }));
    expect(within(region('Rest of season')).getByRole('button', { name: /^Add Breakout Player1/ })).toBeInTheDocument();
  });

  it('name the categories an add helps and costs, without a number nobody could read', async () => {
    const made = seasonMove(1, { add_value: null, drop_value: null, add_average: null, drop_average: null, add_last: [], helps: ['REB', 'BLK', 'FG%', 'STL'], costs: ['3PM'] });
    const { user } = await open(CATS, categoryScreen({ season: seasonView({ moves: [made] }) }));
    await user.click(screen.getByRole('button', { name: 'Add Breakout Player1, drop Fading Player1, helps REB, BLK, FG%. From the engine' }));
    expect(screen.getByText('Helps REB, BLK, FG%, STL')).toBeInTheDocument();
    expect(screen.getByText('Costs 3PM')).toBeInTheDocument();
    expect(screen.getByText(/hasn’t been tested on past seasons for categories/)).toBeInTheDocument();
    expect(screen.queryByText('points a game')).toBeNull();
  });
});

describe('a lock-in league', () => {
  it('leads with the score from the locks tapped here, then decisions, locked players and the opponent', async () => {
    await open(LEAGUE_B, lockScreen());
    expect(screen.getAllByRole('region').map((r) => r.getAttribute('aria-label'))).toEqual(['Score', 'Lock or wait', 'Locked', 'Locked an earlier game?', 'Rivals’ locks']);
    const score = region('Score');
    expect(score).toHaveTextContent('You44.54.5 aheadRivals40.0');
    expect(within(score).getByRole('img', { name: 'You: 1 of 5 locked' })).toBeInTheDocument();
    expect(within(score).getByRole('img', { name: 'Rivals: 1 of 3 locked' })).toBeInTheDocument();
    expect(within(score).getByRole('img', { name: '58% chance to win' })).toBeInTheDocument();
    expect(names('Lock or wait')).toEqual([
      'Mine High, 46.0 on Wednesday. Suggested: lock',
      'Mine Low, 31.5 on Wednesday. Suggested: wait',
      'Mine Done, 24.5 on Tuesday. No suggestion',
    ]);
    expect(names('Locked')).toEqual(['Mine Locked, Mon 44.5']);
  });

  it('opens the reason, Claude’s words and the deadline in the user’s time zone', async () => {
    const { user } = await open(LEAGUE_B, lockScreen());
    await user.click(screen.getByRole('button', { name: /^Mine High/ }));
    expect(screen.getByText(/^Locking is ahead by 6\.2/)).toBeInTheDocument();
    expect(screen.getByText('Claude on 2.')).toBeInTheDocument();
    expect(screen.getByText(/^Decide before Fri 7:30\sPM\.$/)).toBeInTheDocument();
  });

  it('counts a lock the moment it is saved, says the chance to win is older, and undoes it', async () => {
    const { user, api } = await open(LEAGUE_B, lockScreen());
    expect(screen.queryByText(/latest taps/)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'I locked Mine High' }));
    const target: LockTarget = { league_id: LEAGUE_B.id, player_id: lockStarter(2, '').player_id, game_id: gameId(2, 4) };
    expect(api.lock).toHaveBeenCalledWith(target);
    await waitFor(() => expect(region('Score')).toHaveTextContent('You90.550.5 ahead'));
    expect(names('Locked')).toEqual(['Mine High, Wed 46.0', 'Mine Locked, Mon 44.5']);
    expect(screen.queryByRole('button', { name: 'I locked Mine High' })).toBeNull();
    expect(screen.getByText(/latest taps count in the chance to win from the next report/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Mine High, Wed 46.0' }));
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(api.unlock).toHaveBeenCalledWith(target);
    expect(await screen.findByRole('button', { name: 'I locked Mine High' })).toBeInTheDocument();
    expect(region('Score')).toHaveTextContent('You44.5');
  });

  it('keeps the player where he was and says so when a lock can’t be saved', async () => {
    const { user } = await open(LEAGUE_B, lockScreen(), { lock: vi.fn(async () => fail('server', 'The server had a problem.')) });
    await user.click(screen.getByRole('button', { name: 'I locked Mine High' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The server had a problem.');
    expect(screen.getByRole('button', { name: 'I locked Mine High' })).toBeEnabled();
    expect(region('Score')).toHaveTextContent('You44.5');
  });

  it('records my own lock on an earlier game, though he can still lock a later one', async () => {
    const { user, api } = await open(LEAGUE_B, lockScreen());
    const earlier = region('Locked an earlier game?');
    await user.click(within(earlier).getByRole('button', { name: /^Locked an earlier game\?/ }));
    const games = within(earlier).getByRole('group', { name: 'Which game Mine High locked' });
    expect(within(games).getAllByRole('button').map((b) => b.textContent)).toEqual(['Mon 20.0']); // Wednesday's is above
    await user.click(within(games).getByRole('button'));
    const target: LockTarget = { league_id: LEAGUE_B.id, player_id: lockStarter(2, '').player_id, game_id: gameId(2, 2) };
    expect(api.lock).toHaveBeenCalledWith(target);
    expect(await screen.findByRole('button', { name: 'Mine High, Mon 20.0' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'I locked Mine High' })).toBeNull();
    expect(screen.queryByRole('region', { name: 'Locked an earlier game?' })).toBeNull(); // nobody left to mark

    await user.click(screen.getByRole('button', { name: 'Mine High, Mon 20.0' }));
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(api.unlock).toHaveBeenCalledWith(target);
    expect(await screen.findByRole('button', { name: 'I locked Mine High' })).toBeInTheDocument();
    expect(region('Locked an earlier game?')).toBeInTheDocument();
  });

  it('holds a player’s other lock button while a tap on him is being saved', async () => {
    let finish = () => {};
    const lock = vi.fn((target: LockTarget) => new Promise((done) => (finish = () => done(ok({ ...target, locked_at: '2026-11-05T10:00:00Z' })))));
    const { user } = await open(LEAGUE_B, lockScreen(), { lock });
    await user.click(screen.getByRole('button', { name: /^Locked an earlier game\?/ }));
    await user.click(screen.getByRole('button', { name: 'Mon 20.0' }));
    expect(screen.getByRole('button', { name: 'I locked Mine High' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'I locked Mine Low' })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'I locked Mine High' }));
    expect(lock).toHaveBeenCalledTimes(1);
    finish();
    expect(await screen.findByRole('button', { name: 'Mine High, Mon 20.0' })).toBeInTheDocument();
  });

  it('takes the opponent’s locks one tap per game, and undoes them', async () => {
    const { user, api } = await open(LEAGUE_B, lockScreen());
    const theirs = region('Rivals’ locks');
    expect(theirs).toHaveTextContent('1 not known');
    await user.click(within(theirs).getByRole('button', { expanded: false }));
    expect(within(theirs).queryByText('Their Fresh')).toBeNull(); // he hasn't played
    await user.click(within(theirs).getByRole('button', { name: 'Wed 44.5' }));
    expect(api.lock).toHaveBeenCalledWith({ league_id: LEAGUE_B.id, player_id: lockStarter(12, '').player_id, game_id: gameId(12, 4) });
    const undo = await within(theirs).findByRole('button', { name: 'Undo the lock on Their Unknown, Wed 44.5' });
    expect(theirs).toHaveTextContent('All known');
    expect(region('Score')).toHaveTextContent('40.0 behindRivals84.5');
    await user.click(undo);
    expect(await within(theirs).findByRole('button', { name: 'Mon 38.0' })).toBeInTheDocument();
  });

  it('keeps a player on screen after his lock from an earlier day is undone, so it can be put back', async () => {
    const { user, api } = await open(LEAGUE_B, lockScreen());
    await user.click(screen.getByRole('button', { name: 'Mine Locked, Mon 44.5' }));
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    const again = await screen.findByRole('button', { name: 'I locked Mine Locked' });
    expect(region('Score')).toHaveTextContent('You0.0');
    await user.click(screen.getByRole('button', { name: /^Mine Locked, 44\.5 on Monday/ }));
    expect(screen.getByText(/^You undid this lock\./)).toBeInTheDocument();
    await user.click(again);
    expect(api.lock).toHaveBeenCalledWith({ league_id: LEAGUE_B.id, player_id: lockStarter(3, '').player_id, game_id: gameId(3, 2) });
    await waitFor(() => expect(region('Score')).toHaveTextContent('You44.5'));
  });

  it('adds a tap to the locks the report knew when the list never loaded, and undoes one of them', async () => {
    const { user } = await open(LEAGUE_B, lockScreen(), { locks: vi.fn(async () => fail('network')) });
    await user.click(screen.getByRole('button', { name: 'I locked Mine High' }));
    await waitFor(() => expect(region('Score')).toHaveTextContent('You90.550.5 aheadRivals40.0'));
    await user.click(screen.getByRole('button', { name: 'Mine Locked, Mon 44.5' }));
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    await waitFor(() => expect(region('Score')).toHaveTextContent('You46.06.0 aheadRivals40.0'));
  });

  it('shows the locks the report knew when the taps can’t be loaded', async () => {
    await open(LEAGUE_B, lockScreen(), { locks: vi.fn(async () => fail('network')) });
    expect(region('Score')).toHaveTextContent('You44.5');
    expect(screen.queryByText(/latest taps/)).toBeNull();
  });

  it('is calm on the first morning of a week, with nobody locked and no opponent', async () => {
    const made = lockScreen({ opponent: null, matchup: null, locks: { mine: [lockStarter(5, 'Mine Waiting')], theirs: [] } });
    await open(LEAGUE_B, made);
    expect(region('Score')).toHaveTextContent('You0.0');
    expect(screen.getByText('Nothing to decide right now.')).toBeInTheDocument();
    expect(screen.getByText(/^Nobody yet this week\./)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: /’ locks$/ })).toBeNull();
  });

  it('shows the score and the calls still open in the league menu', async () => {
    const { user } = await open(LEAGUE_B, lockScreen());
    await user.click(screen.getByRole('button', { name: /Test League B/ }));
    const league = within(region('Leagues and settings')).getByRole('button', { name: /Test League B/ });
    expect(league).toHaveTextContent('44.5 to 40.0');
    expect(within(league).getByRole('img', { name: '2 locks to decide' })).toBeInTheDocument();
  });

  it('shows the cards when the locks couldn’t be built', async () => {
    await open(LEAGUE_B, lockScreen({ locks: null }), {}, [card({ id: 'lock-in-unavailable', kind: 'recap', title: 'Lock-or-pass calls weren’t built today' })]);
    expect(screen.getByText(/couldn’t be built today/)).toBeInTheDocument();
    expect(screen.getByText('Lock-or-pass calls weren’t built today')).toBeInTheDocument();
  });

  it('says in the roster that a locked player is done, and shows games left under More', async () => {
    const mine = [night(3, 'Mine Locked', { value: 12 })];
    const made = lockScreen({ night: { ...lockScreen().night!, mine }, day_to_day: [mine[0]!.player_id], roster: [{ player_id: mine[0]!.player_id, name: 'Mine Locked', slot: 'PG', days: [{ day: '2026-11-06', status: 'starts' }] }] });
    const { user } = await open(LEAGUE_B, made);
    await user.click(screen.getByRole('button', { name: 'More' }));
    const sheet = within(screen.getByRole('dialog'));
    expect(sheet.getByText(/before locks\. Only a locked game counts\./)).toBeInTheDocument();
    await user.click(sheet.getByRole('button', { name: 'Roster' }));
    await user.click(sheet.getByRole('button', { name: /^Mine Locked/ }));
    expect(sheet.getByText('Locked Mon, 44.5.')).toBeInTheDocument();
    expect(sheet.queryByText(/Plays Fri/)).toBeNull();
    expect(sheet.queryByText('Day to day')).toBeNull(); // nothing left to lower
    await user.click(sheet.getByRole('button', { name: 'Games' }));
    expect(sheet.getByRole('img', { name: 'You have 8, Rivals 7' })).toBeInTheDocument();
    await user.click(sheet.getByRole('button', { name: 'Claude' }));
    expect(sheet.getByText('You lead and it is close.')).toBeInTheDocument();
  });
});

describe('a categories league', () => {
  it('counts who is winning, losing and tied, with a bar for each category', async () => {
    const { user } = await open(CATS, categoryScreen());
    const board = region('Categories');
    expect(within(board).getAllByRole('term').map((t) => `${t.textContent} ${t.nextElementSibling?.textContent}`)).toEqual(['Winning 3', 'Losing 1', 'Tied 1']);
    expect(board).toHaveTextContent('Through Wednesday');
    expect(within(board).getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual([
      'PTS, you 1,412, Rivals 1,388. Winning',
      'AST, you 96, Rivals 118. Losing',
      'STL, you 24, Rivals 24. Tied',
      'FG%, you .481, Rivals .462. Winning',
      'TO, you 47, Rivals 55. Winning',
    ]);
    await user.click(within(board).getByRole('button', { name: /^AST/ }));
    expect(within(board).getByText('22 behind. A big gap.')).toBeInTheDocument();
  });

  it('says won and lost only once the matchup is over, and which week it was', async () => {
    const board = categoryScreen().categories!;
    await open(CATS, categoryScreen({ week: 4, categories: { ...board, final: true } }));
    expect(region('Categories')).toHaveTextContent('Week 3, final');
    expect(within(region('Categories')).getAllByRole('term').map((t) => t.textContent)).toEqual(['Won', 'Lost', 'Tied']);
  });

  it('says so when the categories can’t be counted', async () => {
    await open(CATS, categoryScreen({ categories: null }));
    expect(screen.getByText('The categories can’t be counted yet this week.')).toBeInTheDocument();
  });

  it('shows the count in the menu, and doesn’t claim there is nothing to do', async () => {
    const { user } = await open(CATS, categoryScreen());
    await user.click(screen.getByRole('button', { name: /Test Cats/ }));
    const league = within(region('Leagues and settings')).getByRole('button', { name: /Test Cats/ });
    expect(league).toHaveTextContent('3-1-1');
    expect(within(league).queryByRole('img')).toBeNull();
  });

  it('shows moves when there are any', async () => {
    await open(CATS, categoryScreen({ moves: [move(1)] }));
    expect(region('Moves')).toBeInTheDocument();
  });

  it('writes a night with its sign, and no team total', async () => {
    const mine = [night(1, 'Mine Low', { value: -1.2, expected: 1.2, low: -0.7, high: 3.1, mark: 'below' })];
    const { user } = await open(CATS, categoryScreen({ night: { ...categoryScreen().night!, my_points: null, their_points: null, mine } }));
    await user.click(screen.getByRole('button', { name: 'More' }));
    const team = within(screen.getByRole('dialog')).getByRole('region', { name: 'You last night' });
    expect(team).toHaveTextContent('−1.2');
    expect(team).not.toHaveTextContent('–');
    expect(within(screen.getByRole('dialog')).getByText(/against an average game, which is 0/)).toBeInTheDocument();
  });
});
