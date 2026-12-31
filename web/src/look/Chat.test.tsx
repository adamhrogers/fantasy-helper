import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiResult } from '../api/client';
import type { Chat, ChatTurn } from '../api/types';
import { App } from '../App';
import { chat, chatTurn, fail, fakeApi, fakeAuth, LEAGUE_A, LEAGUE_B, ME, ok, pointsScreen, report, reports, take } from '../test-fixtures';
import { POLL_MS } from '../useChat';

// Talking with Carter, through the whole app.

const DAY = '2026-11-16';

beforeEach(() => {
  window.history.replaceState(null, '', '/');
  window.localStorage.clear();
  vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-11-16T15:00:00Z') });
});

afterEach(() => {
  vi.useRealTimers();
});

/** A server that keeps the turns it is given. */
function server(turns: ChatTurn[] = [], overrides: Parameters<typeof fakeApi>[0] = {}) {
  const held = { turns };
  const api = fakeApi({
    me: vi.fn(async () => ok({ ...ME, chat: true })),
    reports: vi.fn(async () => ok(reports(DAY, [LEAGUE_A, LEAGUE_B].map((league) => report(league, { for_date: DAY, cards: [], screen: pointsScreen() }))))),
    chat: vi.fn(async () => ok(chat(held.turns))),
    say: vi.fn(async (id: string, body: { message: string }) => {
      const turn = chatTurn(held.turns.length + 1, { id, message: body.message });
      held.turns = [...held.turns, turn];
      return ok(turn);
    }),
    ...overrides,
  });
  return { api, held };
}

async function open(api: ReturnType<typeof fakeApi>) {
  const user = userEvent.setup();
  render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
  await user.click(await screen.findByRole('button', { name: 'Carter' }));
  return { user, sheet: within(screen.getByRole('dialog', { name: 'Carter' })) };
}

const box = () => screen.getByRole('textbox', { name: 'Message to Carter' });

it('isn’t there while the chat is switched off', async () => {
  const { api } = server([], { me: vi.fn(async () => ok(ME)) });
  render(<App auth={fakeAuth(true)} api={api} codeSignIn={false} />);
  await screen.findByRole('button', { name: 'More' });
  expect(screen.queryByRole('button', { name: 'Carter' })).toBeNull();
  expect(api.chat).not.toHaveBeenCalled();
});

describe('reading an answer', () => {
  it('shows the call, both sides, and the call it made first with its facts a tap away', async () => {
    const { user, sheet } = await open(server([chatTurn(1)]).api);
    expect(await sheet.findByText('Answer 1.')).toBeInTheDocument();
    expect(sheet.getByText('You are right on his role.')).toBeInTheDocument();
    expect(sheet.getByText('He may cool off.')).toBeInTheDocument();
    expect(sheet.getByText('Partly agrees with you')).toBeInTheDocument();
    expect(sheet.getByText('$1.50 of $15.00 this month, $0.12 of $0.75 today')).toBeInTheDocument();
    expect(sheet.queryByText('He starts now.')).toBeNull();
    await user.click(sheet.getByRole('button', { name: /^Carter’s call before reading your message/ }));
    expect(sheet.getByText('He starts now.')).toBeInTheDocument();
    expect(sheet.getByText('One good week.')).toBeInTheDocument();
    expect(sheet.queryByText('The fact behind: Answer 1.')).toBeNull();
    await user.click(sheet.getAllByRole('button', { name: 'Show the facts behind this' }).at(-1)!);
    expect(sheet.getByText('The fact behind: Answer 1.')).toBeInTheDocument();
  });

  it('says when it changed its mind, what it couldn’t find, and when no answer held up', async () => {
    const changed = chatTurn(1, { missing: ['his news (none saved)'] });
    changed.reply!.changed_because = { text: 'You knew he starts.', facts: ['You said: he starts'] };
    const alone = chatTurn(2, { status: 'facts_only', first: null, reply: null, note: 'My answer didn’t hold up.', facts: ['A fact.', 'Another.'] });
    const { user, sheet } = await open(server([changed, alone]).api);
    expect(await sheet.findByText('Changed its mind.')).toBeInTheDocument();
    expect(sheet.getByText('Carter couldn’t look up: his news (none saved).')).toBeInTheDocument();
    expect(sheet.getByText('My answer didn’t hold up.')).toBeInTheDocument();
    await user.click(sheet.getByRole('button', { name: 'Show the facts (2)' }));
    expect(sheet.getByText('Another.')).toBeInTheDocument();
  });
});

describe('sending a message', () => {
  it('shows the message at once, and the answer when it comes', async () => {
    let finish: (turn: ApiResult<ChatTurn>) => void = () => {};
    const { api, held } = server([], { say: vi.fn(() => new Promise<ApiResult<ChatTurn>>((resolve) => (finish = resolve))) });
    const { user, sheet } = await open(api);
    await user.type(box(), 'Is he\nany good? ');
    await user.click(sheet.getByRole('button', { name: 'Send' }));
    expect(sheet.getByText('Is he any good?')).toBeInTheDocument();
    expect(sheet.getByText(/^Carter is looking things up/)).toBeInTheDocument();
    expect(box()).toHaveValue('');
    await user.type(box(), 'Next');
    expect(sheet.getByRole('button', { name: 'Send' })).toBeDisabled(); // one at a time
    const [id, body] = api.say.mock.calls[0]!;
    expect(body).toEqual({ league_id: LEAGUE_A.id, message: 'Is he any good?' });
    held.turns = [chatTurn(1, { id, message: body.message })];
    await act(async () => finish(ok(held.turns[0]!)));
    expect(await sheet.findByText('Answer 1.')).toBeInTheDocument();
    expect(sheet.getAllByText('Is he any good?')).toHaveLength(1);
    expect(sheet.getByRole('button', { name: 'Send' })).toBeEnabled();
  });

  it('keeps asking when the connection drops before the answer', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'], now: new Date('2026-11-16T15:00:00Z') });
    const { api, held } = server();
    api.say.mockImplementation(async (id: string, body: { message: string }) => {
      held.turns = [chatTurn(1, { id, message: body.message, status: 'open', first: null, reply: null })];
      return fail('network');
    });
    const { user, sheet } = await open(api);
    await user.type(box(), 'Any good?');
    await user.click(sheet.getByRole('button', { name: 'Send' }));
    expect(await sheet.findByText(/^Carter is looking things up/)).toBeInTheDocument();
    expect(sheet.queryByRole('alert')).toBeNull(); // the server has it, so nothing went wrong
    held.turns = [{ ...held.turns[0]!, first: chatTurn(1).first }];
    await act(async () => vi.advanceTimersByTime(POLL_MS));
    expect(await sheet.findByText('Now it’s weighing what you said.')).toBeInTheDocument();
    held.turns = [chatTurn(1, { id: held.turns[0]!.id })];
    await act(async () => vi.advanceTimersByTime(POLL_MS));
    expect(await sheet.findByText('Answer 1.')).toBeInTheDocument();
    const calls = api.chat.mock.calls.length;
    await act(async () => vi.advanceTimersByTime(POLL_MS * 3));
    expect(api.chat.mock.calls).toHaveLength(calls); // done, so it stops asking
  });

  it('gives the words back when they never arrived, and a retry keeps its id', async () => {
    const { api } = server([], { say: vi.fn(async () => fail('network', 'No connection.')) });
    const { user, sheet } = await open(api);
    await user.type(box(), 'Any good?');
    await user.click(sheet.getByRole('button', { name: 'Send' }));
    expect(await sheet.findByRole('alert')).toHaveTextContent('No connection.');
    expect(box()).toHaveValue('Any good?');
    await user.click(sheet.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.say).toHaveBeenCalledTimes(2));
    await user.type(box(), ' Really?');
    await user.click(sheet.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(api.say).toHaveBeenCalledTimes(3));
    const ids = api.say.mock.calls.map(([id]) => id as string);
    expect(ids[1]).toBe(ids[0]);
    expect(ids[2]).not.toBe(ids[0]);
  });

  it('takes its words back out of the box when a lost message turns out to have arrived', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'], now: new Date('2026-11-16T15:00:00Z') });
    const { api } = server();
    const { user, sheet } = await open(api);
    await user.type(box(), 'Any good?');
    api.say.mockImplementation(async () => fail('network', 'No connection.'));
    api.chat.mockImplementation(async () => fail('network', 'No connection.')); // still offline
    await user.click(sheet.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(box()).toHaveValue('Any good?'));
    const [id, body] = api.say.mock.calls[0]!;
    const cut = chatTurn(1, { id, message: body.message, status: 'failed', first: null, reply: null, note: 'It was cut off.' });
    api.chat.mockImplementation(async () => ok(chat([cut])));
    await act(async () => vi.advanceTimersByTime(POLL_MS));
    expect(await sheet.findByText('It was cut off.')).toBeInTheDocument();
    expect(box()).toHaveValue('');
    expect(sheet.queryByText('No connection.')).toBeNull();
    // The server has that id, so sending it again is a new message.
    await user.click(sheet.getByRole('button', { name: 'Send it again' }));
    await waitFor(() => expect(api.say).toHaveBeenCalledTimes(2));
    expect(api.say.mock.calls[1]![0]).not.toBe(id);
  });

  it('waits for a slow answer to how far it got, rather than asking over it', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'], now: new Date('2026-11-16T15:00:00Z') });
    const waiting = chatTurn(1, { status: 'open', first: null, reply: null });
    const { api } = server([waiting]);
    const { sheet } = await open(api);
    await sheet.findByText(/^Carter is looking things up/);
    let finish: (answer: ApiResult<Chat>) => void = () => {};
    api.chat.mockImplementation(() => new Promise<ApiResult<Chat>>((resolve) => (finish = resolve)));
    const before = api.chat.mock.calls.length;
    await act(async () => vi.advanceTimersByTime(POLL_MS * 3));
    expect(api.chat.mock.calls).toHaveLength(before + 1);
    await act(async () => finish(ok(chat([chatTurn(1)]))));
    expect(await sheet.findByText('Answer 1.')).toBeInTheDocument();
  });

  it('loads another league while an answer about the first comes in', async () => {
    const { api } = server();
    let answer: (turn: ApiResult<ChatTurn>) => void = () => {};
    let loadB: (chat: ApiResult<Chat>) => void = () => {};
    api.say.mockImplementation(() => new Promise<ApiResult<ChatTurn>>((resolve) => (answer = resolve)));
    api.chat.mockImplementation((league: string) => (league === LEAGUE_B.id ? new Promise<ApiResult<Chat>>((resolve) => (loadB = resolve)) : Promise.resolve(ok(chat([])))));
    const { user, sheet } = await open(api);
    await user.type(box(), 'Any good?');
    await user.click(sheet.getByRole('button', { name: 'Send' }));
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await user.click(screen.getByRole('button', { name: new RegExp(LEAGUE_A.name) }));
    await user.click(screen.getByRole('button', { name: new RegExp(LEAGUE_B.name) }));
    await user.click(screen.getByRole('button', { name: 'Carter' }));
    await act(async () => answer(ok(chatTurn(1))));
    await act(async () => loadB(ok(chat([chatTurn(7)]))));
    expect(await screen.findByText('Answer 7.')).toBeInTheDocument();
  });

  it('can send a message that was cut off again, as a new one', async () => {
    const { api } = server([chatTurn(1, { status: 'failed', first: null, reply: null, note: 'It was cut off.' })]);
    const { user, sheet } = await open(api);
    await user.type(await screen.findByRole('textbox', { name: 'Message to Carter' }), 'Half written');
    await user.click(await sheet.findByRole('button', { name: 'Send it again' }));
    expect(await sheet.findByText('Answer 2.')).toBeInTheDocument();
    expect(api.say.mock.calls[0]?.[1]).toEqual({ league_id: LEAGUE_A.id, message: 'Message 1' });
    expect(box()).toHaveValue('Half written');
  });

  it('keeps what was being written when the sheet closes, one league at a time', async () => {
    const { user } = await open(server().api);
    await user.type(box(), 'Half a thought');
    await user.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.getByRole('button', { name: 'Carter' })).toHaveFocus();
    await user.click(screen.getByRole('button', { name: 'Carter' }));
    expect(box()).toHaveValue('Half a thought');
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await user.click(screen.getByRole('button', { name: new RegExp(LEAGUE_A.name) }));
    await user.click(screen.getByRole('button', { name: new RegExp(LEAGUE_B.name) }));
    await user.click(screen.getByRole('button', { name: 'Carter' }));
    expect(box()).toHaveValue('');
  });

  it('says when the talk couldn’t be loaded', async () => {
    const chatFails = vi.fn(async (): Promise<ApiResult<Chat>> => fail('network', 'No connection.'));
    const { user, sheet } = await open(server([], { chat: chatFails }).api);
    expect(await sheet.findByText(/No connection/)).toBeInTheDocument();
    chatFails.mockImplementation(async () => ok(chat([chatTurn(1)])));
    await user.click(sheet.getByRole('button', { name: 'Try again' }));
    expect(await sheet.findByText('Answer 1.')).toBeInTheDocument();
  });
});

describe('something that sounds like a take', () => {
  const idea = { player: { id: take(1).player_id, name: 'Hunch Player', espn_id: null }, text: 'He is a fluke.' };
  const withIdea = () => {
    const turn = chatTurn(1);
    turn.reply!.take = idea;
    return turn;
  };

  it('is saved only after a tap and a look at the form', async () => {
    const { api } = server([withIdea()]);
    const { user, sheet } = await open(api);
    await user.click(await sheet.findByRole('button', { name: 'Save as a take' }));
    expect(api.saveTake).not.toHaveBeenCalled();
    const form = within(screen.getByRole('dialog', { name: 'My takes' }));
    expect(form.getByText('Hunch Player')).toBeInTheDocument();
    expect(form.getByLabelText('What’s your take?')).toHaveValue('He is a fluke.');
    await user.click(form.getByRole('button', { name: 'Save take' }));
    expect(api.saveTake).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ player_id: idea.player.id, text: 'He is a fluke.' }));
  });

  it('says so once it is saved', async () => {
    const saved = vi.fn(async () => ok({ takes: [take(1, { text: idea.text })] }));
    const { sheet } = await open(server([withIdea()], { takes: saved }).api);
    expect(await sheet.findByText('Saved in My takes.')).toBeInTheDocument();
    expect(sheet.queryByRole('button', { name: 'Save as a take' })).toBeNull();
  });

  it('never replaces a take that has a player but no words yet', async () => {
    const { api } = server([withIdea()], { findPlayers: vi.fn(async () => ok({ players: [{ id: take(2).player_id, name: 'Someone Else', team: null, positions: [], espn_id: null }] })) });
    const { user } = await open(api);
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await user.click(screen.getByRole('button', { name: new RegExp(LEAGUE_A.name) }));
    await user.click(screen.getByRole('button', { name: 'My takes' }));
    await user.click(await screen.findByRole('button', { name: 'New take' }));
    await user.type(screen.getByLabelText('Who?'), 'some');
    await user.click(await screen.findByRole('button', { name: /^Someone Else/ }));
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await user.click(screen.getByRole('button', { name: 'Carter' }));
    expect(await screen.findByText(/^There’s a take you haven’t finished/)).toBeInTheDocument();
  });

  it('never replaces a take that is half written', async () => {
    const { user, sheet } = await open(server([withIdea()]).api);
    await user.click(await sheet.findByRole('button', { name: 'Save as a take' }));
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await user.click(screen.getByRole('button', { name: 'Carter' }));
    const again = within(screen.getByRole('dialog', { name: 'Carter' }));
    expect(await again.findByText(/^There’s a take you haven’t finished/)).toBeInTheDocument();
    expect(again.queryByRole('button', { name: 'Save as a take' })).toBeNull();
  });
});
