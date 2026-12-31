import type { SaidPart } from '../api/types';
import { Icon } from './icons';

/** A reason in Carter's words, for or against, and under it the facts it points at, as Carter was
 *  given them. `lead` says which side it is, where the icon alone wouldn't. */
export function Why({ why, against, facts, lead }: { why: SaidPart; against?: boolean; facts: boolean; lead?: string }) {
  return (
    <div className={`lk-reason ${against ? 'lk-reason-against' : 'lk-reason-for'}`}>
      <Icon name={against ? 'warning' : 'check'} weight={against ? 2.2 : 3} />
      <div className="lk-why">
        <p>
          {lead && <b>{lead} </b>}
          {why.text}
        </p>
        {facts && <Facts facts={why.facts} />}
      </div>
    </div>
  );
}

export function Facts({ facts }: { facts: string[] }) {
  return (
    <ul className="lk-facts" aria-label="Based on">
      {facts.map((fact) => (
        <li key={fact}>{fact}</li>
      ))}
    </ul>
  );
}
