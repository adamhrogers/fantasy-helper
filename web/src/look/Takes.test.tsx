import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FoundPlayer, Take, TakeBody } from '../api/types';
import { App } from '../App';
import { fail, fakeApi, fakeAuth, LEAGUE_A, NUMBERS, ok, take } from '../test-fixtures';

const NOW = new Date('2026-11-16T15:00:00Z');
const refused = (status: number) => ({ ok: false as const, error: { kind: 'server' as const, message: 'The server didn’t accept this.', status } });
const COLTON: FoundPlayer = { id: '00000000-0000-4000-8000-000000000001', name: 'Colton Murray-Bowles', team: 'TOR', positions: ['PF'], espn_id: '901' };

beforeEach(() => {
  window.localStorage.clear();
  vi.useFakeTimers({ toFake: ['Date'], now: NOW });
});
afterEach(() => {
  vi.useRealTimers();
});

/** Opens the app and then My takes, with these already saved. */
async function open(saved: Take[] = [], replace: Parameters<typeof fakeApi>[0] = {}) {
  const api = fakeApi({ takes: vi.fn(async () => ok({ takes: saved })), findPlayers: vi.fn(async () => ok({ players: [COLTON] })), ...replace });
  const user = userEvent.setup();
  render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
  await openTakes(user);
  return { api, user };
}

async function openTakes(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: /Test League A/ }));
  await user.click(screen.getByRole('button', { name: 'My takes' }));
  return screen.findByRole('dialog', { name: 'My takes' });
}

async function fill(user: ReturnType<typeof userEvent.setup>, why = 'Barnes is out and his minutes went up') {
  await user.click(screen.getByRole('button', { name: 'New take' }));
  await user.type(screen.getByLabelText('Who?'), 'mur bow');
  await user.click(await screen.findByRole('button', { name: /Colton Murray-Bowles/ }));
  await user.click(screen.getByRole('button', { name: 'Better' }));
  await user.click(screen.getByRole('button', { name: '4 of 5, Very sure' }));
  await user.type(screen.getByLabelText('What’s your take?'), why);
}

const save = (user: ReturnType<typeof userEvent.setup>) => user.click(screen.getByRole('button', { name: 'Save take' }));

describe('writing a take', () => {
  it('saves who, the words, which way and how sure, for the rest of the season unless told otherwise', async () => {
    const { api, user } = await open();
    await fill(user, 'Barnes is out{Enter}and his minutes went up ');
    await save(user);
    expect(api.saveTake).toHaveBeenCalledExactlyOnceWith(expect.stringMatching(/^[0-9a-f-]{36}$/), {
      player_id: COLTON.id, direction: 'beat', horizon_days: null, conviction: 4, text: 'Barnes is out and his minutes went up', supersedes_id: null,
    } satisfies TakeBody);
    expect(await screen.findByRole('heading', { name: 'My takes' })).toBeInTheDocument(); // back on the list
    expect(api.takes).toHaveBeenCalledTimes(2);
  });

  it('says what is missing, one thing at a time, and sends nothing', async () => {
    const { api, user } = await open();
    await user.click(screen.getByRole('button', { name: 'New take' }));
    const missing = async (words: string) => {
      await save(user);
      expect(screen.getByRole('alert')).toHaveTextContent(words);
    };
    await missing('Pick a player.');
    await user.type(screen.getByLabelText('Who?'), 'murray');
    await user.click(await screen.findByRole('button', { name: /Colton Murray-Bowles/ }));
    await missing('Write your take');
    expect(api.saveTake).not.toHaveBeenCalled();
  });

  it('needs only a player and the words', async () => {
    const { api, user } = await open();
    await user.click(screen.getByRole('button', { name: 'New take' }));
    await user.type(screen.getByLabelText('Who?'), 'mur');
    await user.click(await screen.findByRole('button', { name: /Colton Murray-Bowles/ }));
    await user.type(screen.getByLabelText('What’s your take?'), 'Hold him even when Barnes is back');
    for (const name of ['Better', '2 of 5, Leaning']) {
      await user.click(screen.getByRole('button', { name }));
      await user.click(screen.getByRole('button', { name })); // a second tap takes it back
    }
    await save(user);
    expect(api.saveTake).toHaveBeenCalledExactlyOnceWith(expect.any(String), {
      player_id: COLTON.id, direction: null, horizon_days: null, conviction: null, text: 'Hold him even when Barnes is back', supersedes_id: null,
    } satisfies TakeBody);
  });

  it('shows his numbers so far and what the app expects, as soon as he is picked', async () => {
    const { api, user } = await open();
    await fill(user);
    expect(api.playerNumbers).toHaveBeenCalledExactlyOnceWith(COLTON.id, LEAGUE_A.id); // the league that is open
    const table = screen.getByRole('table', { name: 'His numbers a game' });
    expect(within(table).getByRole('row', { name: /^So far/ })).toHaveTextContent('So far31.427.414.27.12.31.20.90.6');
    expect(within(table).getByRole('row', { name: /^Expected/ })).toHaveTextContent('Expected33.228.915.67.42.51.11.00.7');
    expect(screen.getByText(/his 28 games this season.*FPTS is fantasy points in Test League A\.$/)).toBeInTheDocument();
  });

  it('leaves fantasy points out where the league has none', async () => {
    const { user } = await open([], { playerNumbers: vi.fn(async () => ok({ ...NUMBERS, fantasy_points: null })) });
    await fill(user);
    expect(within(screen.getByRole('table', { name: 'His numbers a game' })).getByRole('row', { name: /^Expected/ })).toHaveTextContent('Expected28.915.6');
    expect(screen.queryByText(/FPTS/)).toBeNull();
  });

  it.each([
    ['couldn’t be loaded', async () => fail('network', 'No connection.')],
    ['has no numbers', async () => ok({ games: 0, so_far: null, expected: null, projection: null, fantasy_points: { so_far: null, expected: null } })],
    ['has none for him', async () => ok({ ...NUMBERS, projection: 'stand_in' as const })],
    ['is ESPN’s projection', async () => ok({ ...NUMBERS, games: 0, so_far: null })],
  ])('says when his line %s, and saves all the same', async (words, playerNumbers) => {
    const { api, user } = await open([], { playerNumbers: vi.fn(playerNumbers) as never });
    await fill(user);
    expect(await screen.findByText(new RegExp(words))).toBeInTheDocument();
    await save(user);
    expect(api.saveTake).toHaveBeenCalledTimes(1);
  });

  it('sends the same take under the same id after a lost answer, and a changed one under a new id', async () => {
    const saveTake = vi.fn(async () => fail('network', 'Couldn’t reach the server.'));
    const { user } = await open([], { saveTake });
    await fill(user);
    await save(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t reach the server.');
    await save(user);
    await user.click(screen.getByRole('button', { name: '14 days' }));
    await save(user);
    const ids = (saveTake.mock.calls as unknown as [string, TakeBody][]).map(([id]) => id);
    expect(ids).toHaveLength(3);
    expect(ids[1]).toBe(ids[0]);
    expect(ids[2]).not.toBe(ids[0]);
  });

  it('keeps what was typed when the sheet is closed by accident', async () => {
    const { user } = await open();
    await fill(user, 'A long reason');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('button', { name: /Test League A/ })).toHaveFocus();
    await openTakes(user);
    expect(screen.getByLabelText('What’s your take?')).toHaveValue('A long reason');
    expect(screen.getByRole('button', { name: 'Better' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('saves once when the sheet is closed after a lost answer and opened again', async () => {
    const saveTake = vi.fn(async () => fail('network', 'Couldn’t reach the server.'));
    const { user } = await open([], { saveTake });
    await fill(user);
    await save(user);
    await screen.findByRole('alert');
    await user.keyboard('{Escape}');
    await openTakes(user);
    await save(user);
    const [first, second] = saveTake.mock.calls as unknown as [string, TakeBody][];
    expect(second).toEqual(first); // the id too, so the server saves one
  });

  it('replaces a take whose answer was lost, when the words were changed since', async () => {
    const saveTake = vi.fn().mockResolvedValueOnce(fail('network', 'No connection.')).mockResolvedValue(ok(take(5)));
    const takes = vi.fn(async () => ok({ takes: saveTake.mock.calls.map(([id]) => take(1, { id: id as string, player_id: COLTON.id })) }));
    const { user } = await open([], { saveTake, takes });
    await fill(user);
    await save(user);
    await screen.findByRole('alert');
    await user.type(screen.getByLabelText('What’s your take?'), ' for good');
    await save(user);
    await screen.findByRole('heading', { name: 'My takes' });
    const [[first], [second, body]] = saveTake.mock.calls as [string, TakeBody][] as [[string, TakeBody], [string, TakeBody]];
    expect(second).not.toBe(first);
    expect(body.supersedes_id).toBe(first); // it had arrived after all
  });

  it('doesn’t save a changed take while it can’t tell whether the first one arrived', async () => {
    const saveTake = vi.fn(async () => fail('network', 'No connection.'));
    const { api, user } = await open([], { saveTake });
    await fill(user);
    await save(user);
    api.takes.mockResolvedValue(fail('network', 'Still no connection.'));
    await user.type(screen.getByLabelText('What’s your take?'), ' for good');
    await save(user);
    expect(await screen.findByText('Still no connection.')).toBeInTheDocument();
    expect(saveTake).toHaveBeenCalledTimes(1);
    api.takes.mockResolvedValue(ok({ takes: [] })); // it hadn't
    await save(user);
    expect((saveTake.mock.calls as unknown as [string, TakeBody][])[1]?.[1].supersedes_id).toBeNull();
  });

  it('holds still while it saves, also when the sheet is closed and opened meanwhile', async () => {
    let answer: (result: unknown) => void = () => {};
    const { api, user } = await open([], { saveTake: vi.fn(() => new Promise((done) => (answer = done))) });
    await fill(user);
    await save(user);
    await user.keyboard('{Escape}');
    await openTakes(user);
    expect(screen.getByLabelText('What’s your take?')).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Saving…' }));
    expect(api.saveTake).toHaveBeenCalledTimes(1);
    answer(ok(take(1)));
    expect(await screen.findByRole('button', { name: 'New take' })).toBeInTheDocument();
  });

  it('says what the season’s end means for a season take', async () => {
    const { user } = await open([], { saveTake: vi.fn(async () => refused(422)) });
    await fill(user);
    await save(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('pick 7, 14 or 30 days');
  });

  it('asks for players once the typing stops, and says when nobody matches', async () => {
    const findPlayers = vi.fn(async () => ok({ players: [] }));
    const { user } = await open([], { findPlayers });
    await user.click(screen.getByRole('button', { name: 'New take' }));
    await user.type(screen.getByLabelText('Who?'), 'zzz');
    expect(await screen.findByText('No player matches “zzz”.')).toBeInTheDocument();
    expect(findPlayers).toHaveBeenCalledExactlyOnceWith('zzz');
  });
});

describe('the list', () => {
  it('shows a take that is only words, and says nothing about better or worse', async () => {
    await open([take(6, { player_name: 'Di Words', direction: null, conviction: null, text: 'Her coach trusts her' })]);
    const row = await screen.findByRole('listitem', { name: 'Take on Di Words' });
    expect(row).toHaveTextContent('Di WordsHer coach trusts herRest of season · Said Wed, Nov 4');
  });

  const now = take(1, { player_name: 'Ada Now', text: 'She runs the offense now' });
  const old = take(2, { player_name: 'Bo Then', direction: 'trail', superseded_by_id: now.id });
  const over = take(3, { player_name: 'Cy Over', horizon_days: 7, window_end: '2026-11-11T15:00:00Z' });

  it('shows what the user thinks now, with the reason, and the rest behind a tap', async () => {
    const { user } = await open([now, old, over]);
    const row = await screen.findByRole('listitem', { name: 'Take on Ada Now' });
    expect(row).toHaveTextContent('Better than expected');
    expect(row).toHaveTextContent('She runs the offense now');
    expect(row).toHaveTextContent('Rest of season · Very sure · Said Wed, Nov 4');
    expect(screen.queryByText('Bo Then')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Earlier takes (2)' }));
    expect(screen.getByRole('listitem', { name: 'Take on Bo Then' })).toHaveTextContent('You changed your mind');
    const done = screen.getByRole('listitem', { name: 'Take on Cy Over' });
    expect(done).toHaveTextContent('Until Wed, Nov 11');
    expect(within(done).queryByRole('button')).toBeNull();
  });

  it('changes a mind with a new take that starts from the old one and names it', async () => {
    const { api, user } = await open([now]);
    await user.click(await screen.findByRole('button', { name: 'Change your mind about Ada Now' }));
    expect(screen.queryByRole('button', { name: 'Change' })).toBeNull(); // about the same player
    await user.click(screen.getByRole('button', { name: 'Worse' }));
    await save(user);
    expect(api.saveTake).toHaveBeenCalledWith(expect.any(String), {
      player_id: now.player_id, direction: 'trail', horizon_days: null, conviction: 4, text: 'She runs the offense now', supersedes_id: now.id,
    });
  });

  it('replaces the newest one when that take was already replaced somewhere else', async () => {
    const newer = take(4, { player_id: now.player_id, player_name: 'Ada Now', text: 'She lost the job', supersedes_id: now.id });
    const takes = vi.fn().mockResolvedValueOnce(ok({ takes: [now] })).mockResolvedValue(ok({ takes: [newer, { ...now, superseded_by_id: newer.id }] }));
    const saveTake = vi.fn().mockResolvedValueOnce(refused(409)).mockResolvedValue(ok(take(5)));
    const { user } = await open([], { takes, saveTake });
    await user.click(await screen.findByRole('button', { name: 'Change your mind about Ada Now' }));
    await save(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('You already changed your mind: “She lost the job”');
    await save(user);
    expect((saveTake.mock.calls as [string, TakeBody][]).map(([, body]) => body.supersedes_id)).toEqual([now.id, newer.id]);
  });

  it('isn’t put back by an old answer that comes late', async () => {
    let late: (result: unknown) => void = () => {};
    const takes = vi.fn().mockImplementationOnce(() => new Promise((done) => (late = done))).mockResolvedValue(ok({ takes: [now] }));
    const { user } = await open([], { takes });
    await fill(user);
    await save(user);
    await screen.findByRole('listitem', { name: 'Take on Ada Now' });
    await act(async () => late(ok({ takes: [] })));
    expect(screen.getByRole('listitem', { name: 'Take on Ada Now' })).toBeInTheDocument();
  });

  it('says when the takes couldn’t be loaded, and tries again', async () => {
    const takes = vi.fn().mockResolvedValueOnce(fail('network', 'No connection.')).mockResolvedValue(ok({ takes: [now] }));
    const { user } = await open([], { takes });
    expect(await screen.findByRole('alert')).toHaveTextContent('No connection.');
    expect(screen.queryByText(/No takes right now/)).toBeNull(); // not known, so not said
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getByRole('listitem', { name: 'Take on Ada Now' })).toBeInTheDocument());
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
