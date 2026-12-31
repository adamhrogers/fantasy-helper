import { useEffect, useRef, useState } from 'react';
import type { ChatCall, ChatFirst, ChatReply, ChatTake, ChatTurn, Take } from '../api/types';
import { LoadProblem } from '../components/Notices';
import { formatDay, formatTime, todayIn } from '../lib/freshness';
import type { ChatState } from '../useChat';
import { Confidence } from './Confidence';
import { Face, type Badge } from './Face';
import { Icon } from './icons';
import { useSheet } from './useSheet';
import { Facts, Why } from './Why';

export const MESSAGE_MAX = 2000; // the server's limit (domain/chat.py)

const AGREES: Record<ChatReply['agrees'], string> = {
  yes: 'Agrees with you',
  partly: 'Partly agrees with you',
  no: 'Disagrees with you',
  no_opinion_given: '',
};

const dollars = (amount: number) => `$${amount.toFixed(2)}`;

function Person({ person, badge, size }: { person: NonNullable<ChatCall['player']>; badge: Badge | null; size?: 'sm' }) {
  return <Face player={{ player_id: person.id, name: person.name }} espnIds={person.espn_id ? { [person.id]: person.espn_id } : {}} badge={badge} size={size} />;
}

/** What Carter would do, in pictures and words. */
function Call({ call, confidence }: { call: ChatCall | null; confidence: string }) {
  if (!call) return null;
  const badge = call.does === 'add' || call.does === 'drop' ? call.does : null;
  return (
    <span className="lk-call">
      {call.player && call.does !== 'trade' && <Person person={call.player} badge={badge} />}
      {call.drop && <Person person={call.drop} badge="drop" size="sm" />}
      <b>{call.words}</b>
      <Confidence word={confidence} />
      <span className="sr-only">, {confidence} confidence</span>
    </span>
  );
}

function FactsToggle({ open, onFlip }: { open: boolean; onFlip: () => void }) {
  return (
    <button type="button" className="lk-plain lk-facts-toggle" aria-expanded={open} onClick={onFlip}>
      {open ? 'Hide the facts behind this' : 'Show the facts behind this'}
    </button>
  );
}

/** The call Carter made before it read the message, so agreeing with the user can't be flattery. */
function First({ first }: { first: ChatFirst }) {
  const [open, setOpen] = useState(false);
  const [facts, setFacts] = useState(false);
  return (
    <div className="lk-first">
      <button type="button" className="lk-plain lk-first-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className="lk-first-call">
          <span className="lk-muted">Carter’s call before reading your message</span>
          {first.call ? <Call call={first.call} confidence={first.confidence} /> : <span>{first.view.text}</span>}
        </span>
        <span className="lk-chevron">
          <Icon name="chevron" />
        </span>
      </button>
      {open && (
        <div className="lk-note">
          {first.call && <p>{first.view.text}</p>}
          {facts && <Facts facts={first.view.facts} />}
          {first.reasons.map((why) => (
            <Why key={why.text} why={why} facts={facts} />
          ))}
          <Why why={first.against} against facts={facts} />
          <FactsToggle open={facts} onFlip={() => setFacts(!facts)} />
        </div>
      )}
    </div>
  );
}

function Reply({ reply }: { reply: ChatReply }) {
  const [facts, setFacts] = useState(false);
  return (
    <div className="lk-reply">
      <Call call={reply.call} confidence={reply.confidence} />
      <div className="lk-why">
        <p>{reply.answer.text}</p>
        {facts && <Facts facts={reply.answer.facts} />}
      </div>
      {reply.changed_because && (
        <div className="lk-why">
          <p>
            <b>Changed its mind.</b> {reply.changed_because.text}
          </p>
          {facts && <Facts facts={reply.changed_because.facts} />}
        </div>
      )}
      {reply.case_for && <Why lead="For:" why={reply.case_for} facts={facts} />}
      {reply.case_against && <Why lead="Against:" why={reply.case_against} against facts={facts} />}
      {AGREES[reply.agrees] && <p className="lk-muted">{AGREES[reply.agrees]}</p>}
      <FactsToggle open={facts} onFlip={() => setFacts(!facts)} />
    </div>
  );
}

/** Carter heard something that sounds like a take. Only a tap makes it one. */
function TakeIdea({ idea, takes, writing, onTake }: { idea: ChatTake; takes: Take[] | null; writing: boolean; onTake: (idea: ChatTake) => void }) {
  const saved = takes?.some((take) => take.player_id === idea.player.id && take.text === idea.text);
  return (
    <div className="lk-note lk-idea">
      <p>
        <b>Your take on {idea.player.name}?</b> “{idea.text}”
      </p>
      {saved ? (
        <p className="lk-muted">Saved in My takes.</p>
      ) : writing ? (
        <p className="lk-muted">There’s a take you haven’t finished in My takes. Save or cancel that one to save this.</p>
      ) : (
        <button type="button" className="lk-choice" onClick={() => onTake(idea)}>
          <Icon name="take" weight={2.2} /> Save as a take
        </button>
      )}
    </div>
  );
}

const WAITING = 'Carter is looking things up. This can take a few minutes, and you can close this meanwhile.';

function Turn({ turn, last, when, state, takes, writing, onTake }: { turn: ChatTurn; last: boolean; when: string; state: ChatState; takes: Take[] | null; writing: boolean; onTake: (idea: ChatTake) => void }) {
  const [facts, setFacts] = useState(false);
  return (
    <>
      <Said words={turn.message} when={when} />
      {turn.first && <First first={turn.first} />}
      {turn.reply && <Reply reply={turn.reply} />}
      {turn.status === 'open' && <p className="lk-quiet">{turn.first ? 'Now it’s weighing what you said.' : WAITING}</p>}
      {turn.note && <p>{turn.note}</p>}
      {turn.facts.length > 0 && (
        <>
          <button type="button" className="lk-plain lk-facts-toggle" aria-expanded={facts} onClick={() => setFacts(!facts)}>
            {facts ? 'Hide the facts' : `Show the facts (${turn.facts.length})`}
          </button>
          {facts && <Facts facts={turn.facts} />}
        </>
      )}
      {turn.missing.length > 0 && <p className="lk-muted">Carter couldn’t look up: {turn.missing.join('; ')}.</p>}
      {turn.reply?.take && <TakeIdea idea={turn.reply.take} takes={takes} writing={writing} onTake={onTake} />}
      {last && turn.status === 'failed' && (
        <button type="button" className="lk-choice" disabled={state.busy} onClick={() => void state.send(turn.message)}>
          Send it again
        </button>
      )}
    </>
  );
}

function Said({ words, when }: { words: string; when?: string }) {
  return (
    <div className="lk-said">
      <p>
        <span className="sr-only">You: </span>
        {words}
      </p>
      {when && <span className="lk-muted">{when}</span>}
    </div>
  );
}

/** The talk with Carter about one league, over the page (ADR 0072). */
export function Chat({ state, league, takes, writing, now, timeZone, onTake, onClose }: { state: ChatState; league: string; takes: Take[] | null; /** An unfinished take is waiting in My takes. */ writing: boolean; now: Date; timeZone: string; onTake: (idea: ChatTake) => void; onClose: () => void }) {
  const sheet = useSheet(onClose);
  const latest = useRef<HTMLLIElement>(null);
  const { chat, error, load, words, sent, busy, problem } = state;
  useEffect(() => {
    void load(); // each time it opens
  }, [load]);

  const turns = chat?.turns ?? [];
  const newest = turns.at(-1);
  // To the top of the newest message, whose answer grows below it.
  const place = `${newest?.id ?? ''} ${sent ?? ''}`;
  useEffect(() => {
    latest.current?.scrollIntoView?.({ block: 'start' });
  }, [place]);

  const today = todayIn(timeZone, now);
  const when = (at: string) => {
    const day = todayIn(timeZone, new Date(at));
    return `${day === today ? '' : `${formatDay(day)}, `}${formatTime(at, timeZone)}`;
  };
  return (
    <div className="lk-over">
      <button type="button" className="lk-plain lk-behind" onClick={onClose} tabIndex={-1} aria-hidden="true" />
      <div className="lk-sheet" role="dialog" aria-modal="true" aria-label="Carter" ref={sheet} tabIndex={-1}>
        <div className="lk-sheet-top lk-sheet-title">
          <h2 className="lk-chat-title">
            Carter <span className="lk-muted lk-cut">{league}</span>
          </h2>
          <button type="button" className="lk-plain lk-round" onClick={onClose} aria-label="Close">
            <Icon name="close" size={22} />
          </button>
        </div>
        <div className="lk-sheet-body">
          {error && <LoadProblem error={error} onRetry={() => void load()} />}
          {!chat && !error && <p className="lk-quiet">Loading…</p>}
          {chat && turns.length === 0 && !sent && (
            <>
              <p>Ask about a player, a move or your week. Carter makes its own call from the facts first. Then it reads what you think, and gives you both sides.</p>
              <p className="lk-muted">Carter runs on Claude. Your message, your takes on the players and this league’s facts go to Anthropic, and to LangSmith, which keeps a record of each answer.</p>
            </>
          )}
          <ol className="lk-turns" aria-live="polite">
            {turns.map((turn) => (
              <li key={turn.id} ref={turn === newest && !sent ? latest : undefined}>
                <Turn turn={turn} last={turn === newest} when={when(turn.created_at)} state={state} takes={takes} writing={writing} onTake={onTake} />
              </li>
            ))}
            {sent && (
              <li ref={latest}>
                <Said words={sent} />
                <p className="lk-quiet">{WAITING}</p>
              </li>
            )}
          </ol>
        </div>
        <form
          className="lk-composer"
          onSubmit={(event) => {
            event.preventDefault();
            void state.send();
          }}
        >
          {problem && (
            <p className="banner banner-stale" role="alert">
              {problem}
            </p>
          )}
          <div className="lk-composer-row">
            <textarea rows={2} aria-label="Message to Carter" placeholder="What are you thinking?" value={words} maxLength={MESSAGE_MAX} onChange={(event) => state.setWords(event.target.value)} />
            <button type="submit" disabled={busy || !words.trim()}>
              Send
            </button>
          </div>
          {chat && (
            <p className="lk-muted">
              {dollars(chat.month_usd)} of {dollars(chat.month_limit_usd)} this month, {dollars(chat.today_usd)} of {dollars(chat.day_limit_usd)} today
            </p>
          )}
        </form>
      </div>
    </div>
  );
}
