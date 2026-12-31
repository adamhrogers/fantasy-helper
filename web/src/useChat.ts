import { useCallback, useEffect, useRef, useState } from 'react';
import type { Api, ApiError } from './api/client';
import type { Chat, ChatTurn } from './api/types';

/** How often to ask how far an answer has got. */
export const POLL_MS = 4000;

export interface ChatState {
  /** The league's latest talk; null until loaded. */
  chat: Chat | null;
  error: ApiError | null;
  load: () => Promise<void>;
  /** What is being written to Carter in this league. */
  words: string;
  setWords: (words: string) => void;
  /** Sends what was written, or an earlier message again. */
  send: (again?: string) => Promise<void>;
  /** The message on its way, until the server's list has it. */
  sent: string | null;
  /** An answer is on its way, in this league or another: Carter takes one message at a time. */
  busy: boolean;
  /** Why the message wasn't sent. */
  problem: string | null;
}

interface Sending {
  id: string;
  leagueId: string;
  message: string;
}

/** One line, the way the server takes it. */
const oneLine = (words: string) => words.replace(/\s+/g, ' ').trim();

const isOpen = (turn: ChatTurn) => turn.status === 'open';

/** The talk with Carter, one league at a time. Home holds it, not the sheet, so closing the sheet
 *  loses nothing: not the words typed, not an answer on its way, and not the id a retry needs. An
 *  answer takes longer than a phone may hold a connection, so while one is on its way, and `shown`,
 *  this also asks how far it got. */
export function useChat(api: Api, leagueId: string | null, shown: boolean): ChatState {
  const [chats, setChats] = useState<Record<string, Chat>>({});
  const [written, setWritten] = useState<Record<string, string>>({});
  const [sending, setSending] = useState<Sending | null>(null);
  const [error, setError] = useState<{ leagueId: string; error: ApiError } | null>(null);
  const [problem, setProblem] = useState<{ leagueId: string; text: string } | null>(null);
  const loads = useRef(0);
  const tried = useRef<Sending | null>(null); // a message whose answer never came

  const fetchChat = useCallback(async (id: string): Promise<Chat | null> => {
    const mine = ++loads.current;
    const result = await api.chat(id);
    // An answer that was overtaken by a later request may be from before a message.
    if (mine === loads.current) {
      if (result.ok) setChats((all) => ({ ...all, [id]: result.data }));
      setError(result.ok ? null : { leagueId: id, error: result.error });
    }
    return result.ok ? result.data : null;
  }, [api]);

  const load = useCallback(async () => {
    if (leagueId) await fetchChat(leagueId);
  }, [fetchChat, leagueId]);

  const chat = (leagueId && chats[leagueId]) || null;
  const waiting = sending !== null || Boolean(chat?.turns.some(isOpen));
  useEffect(() => {
    if (!shown || !waiting) return;
    const timer = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(timer);
  }, [shown, waiting, load]);

  const setWords = useCallback((words: string) => {
    if (leagueId) setWritten((all) => ({ ...all, [leagueId]: words }));
  }, [leagueId]);

  const send = async (again?: string) => {
    const message = oneLine(again ?? (leagueId ? (written[leagueId] ?? '') : ''));
    if (!leagueId || !message || waiting) return;
    // The same message sent again (a lost answer) keeps its id, so it is answered and paid for once.
    const last = tried.current;
    const mine = last?.leagueId === leagueId && last.message === message ? last : { id: crypto.randomUUID(), leagueId, message };
    tried.current = mine;
    setSending(mine);
    setProblem(null);
    if (again === undefined) setWords('');
    const result = await api.say(mine.id, { league_id: leagueId, message });
    if (result.ok) {
      // Shown even if the list below can't be loaded.
      const turn = result.data;
      setChats((all) => {
        const before = all[leagueId];
        return before ? { ...all, [leagueId]: { ...before, turns: [...before.turns.filter((t) => t.id !== turn.id), turn] } } : all;
      });
    }
    const now = await fetchChat(leagueId);
    if (result.ok || now?.turns.some((turn) => turn.id === mine.id)) tried.current = null; // the server has it
    else {
      if (again === undefined) setWritten((all) => ({ ...all, [leagueId]: all[leagueId] || message }));
      const text = result.error.status === 409 ? 'Carter is still answering another message of yours. Try again when it’s done.' : result.error.message;
      setProblem({ leagueId, text });
    }
    setSending(null);
  };

  return {
    chat,
    error: error?.leagueId === leagueId ? error.error : null,
    load,
    words: (leagueId && written[leagueId]) || '',
    setWords,
    send,
    sent: sending && sending.leagueId === leagueId && !chat?.turns.some((turn) => turn.id === sending.id) ? sending.message : null,
    busy: waiting,
    problem: problem?.leagueId === leagueId ? problem.text : null,
  };
}
