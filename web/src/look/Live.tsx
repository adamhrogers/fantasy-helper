import { useState } from 'react';
import type { LiveChange, LiveUpdate } from '../api/types';
import { formatTime } from '../lib/freshness';
import { Icon } from './icons';

/** What happened to him, and to whose team: `mine` is null for a player on neither. */
function said({ kind, mine }: LiveChange, opponent: string): string {
  const team = mine === null ? 'another team' : mine ? 'your team' : opponent;
  switch (kind) {
    case 'out':
      return 'is out';
    case 'day_to_day':
      return 'is day to day';
    case 'active':
      return 'is off the injury list';
    case 'ruled_out':
      return 'is ruled out of his next game';
    case 'added':
      return `joined ${team}`;
    case 'dropped':
      return mine === null ? 'was dropped' : `left ${team}`;
    case 'started':
      return `is starting for ${team}`;
    case 'benched':
      return `is on the bench for ${team}`;
    case 'reserve':
      return `is on injured reserve for ${team}`;
  }
}

/** The numbers below were worked out again since the morning, and why (ADR 0073). A tap shows every
 *  change with its time. Nothing here on a day without one. */
export function Live({ live, opponent, when, timeZone }: { live: LiveUpdate; opponent: string; when: string; timeZone: string }) {
  const [open, setOpen] = useState(false);
  const [first, ...others] = live.changes;
  if (first === undefined) return null;
  return (
    <div className="lk-warn lk-live">
      <button type="button" className="lk-plain" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name="refresh" weight={2.2} />
        <span className={open ? '' : 'lk-cut'}>
          <b>Updated {when}</b>
          {!open && `: ${first.name} ${said(first, opponent)}`}
        </span>
        {!open && others.length > 0 && <b>+{others.length}</b>}
        <span className="lk-chevron">
          <Icon name="chevron" />
        </span>
      </button>
      {open && (
        <ul>
          {live.changes.map((change) => (
            <li key={`${change.player_id} ${change.kind}`}>
              {change.name} {said(change, opponent)}
              <span className="lk-muted"> · {formatTime(change.at, timeZone)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
