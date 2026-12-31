import { useState } from 'react';
import type { AgentPick as Pick, LeagueScreen, PickedPlayer, PickWhy } from '../api/types';
import { weekday } from '../lib/chart';
import type { EspnIds } from '../lib/players';
import { sentence, shortName, tenths } from '../lib/screen';
import { Confidence } from './Confidence';
import { Face } from './Face';
import { Icon } from './icons';
import { Listed, listedWords, useListed } from './Listed';

const games = (n: number) => `${n} ${n === 1 ? 'game' : 'games'}`;

/** A reason in Claude's words, and under it the facts it points at, as Claude was given them. */
function Why({ why, against, facts }: { why: PickWhy; against?: boolean; facts: boolean }) {
  return (
    <div className={`lk-reason ${against ? 'lk-reason-against' : 'lk-reason-for'}`}>
      <Icon name={against ? 'warning' : 'check'} weight={against ? 2.2 : 3} />
      <div className="lk-why">
        <p>{why.text}</p>
        {facts && (
          <ul className="lk-facts" aria-label="Based on">
            {why.facts.map((fact) => (
              <li key={fact}>{fact}</li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

/** Who Claude chose from, and who couldn't be chosen, and why. */
function chosenFrom({ offered, considered, hurt, no_games: idle, unmatched }: Pick): string {
  const left = [
    hurt > 0 && `${hurt} listed out`,
    idle > 0 && `${idle} with no game in those days`,
    unmatched > 0 && `${unmatched} we couldn’t match to this league’s site`,
  ].filter(Boolean);
  const all = `${considered} free ${considered === 1 ? 'agent who has' : 'agents who have'} played this season`;
  const how = offered < considered ? `${offered} of the ${all}: the most projected, then the best of the last week` : all;
  return `Claude chose from ${how}.${left.length > 0 ? ` Left out: ${left.join(', ')}.` : ''}`;
}

/** Claude's own add of the day, beside the one the numbers alone would make (ADR 0067). Claude picks
 *  before it hears any of the user's takes. */
export function AgentPick({ pick, adds, espnIds }: { pick: Pick; adds: LeagueScreen['adds']; espnIds: EspnIds }) {
  const [open, setOpen] = useState(false);
  const [facts, setFacts] = useState(false);
  const listed = useListed();
  const said = (player: PickedPlayer) => `${player.name}${listedWords(listed(player.player_id))}`;
  const same = pick.pick.player_id === pick.numbers.player_id;
  const worth = (player: PickedPlayer) => `${tenths(player.projected)} ${pick.points ? 'projected points' : 'projected category score'}`;
  const days = `${weekday(pick.day)} to ${weekday(pick.last)}`;
  return (
    <section className="lk-card" aria-label="Claude’s own add">
      <div className="lk-head">
        <h2>Claude’s own add</h2>
        <span className="lk-muted">{days}</span>
      </div>
      <button
        type="button"
        className="lk-plain lk-move"
        aria-expanded={open}
        aria-label={`Claude would add ${said(pick.pick)}, ${worth(pick.pick)} in ${games(pick.pick.games)}, ${pick.confidence} confidence`}
        onClick={() => setOpen(!open)}
      >
        <Face player={pick.pick} espnIds={espnIds} size="lg" badge="add" />
        <span className="lk-move-names">
          <b>{shortName(pick.pick.name)}</b>
          <Listed id={pick.pick.player_id} />
          <span>
            {tenths(pick.pick.projected)} projected{pick.points ? '' : ' score'}, {games(pick.pick.games)}
          </span>
        </span>
        <Confidence word={pick.confidence} />
        <span className="lk-chevron">
          <Icon name="chevron" />
        </span>
      </button>
      <p className="lk-quiet">{same ? 'The numbers alone say the same player.' : sentence(`The numbers alone say ${said(pick.numbers)}: ${worth(pick.numbers)} in ${games(pick.numbers.games)}`)}</p>
      {open && (
        <div className="lk-note">
          {pick.reasons.map((why) => (
            <Why key={why.text} why={why} facts={facts} />
          ))}
          <Why why={pick.against} against facts={facts} />
          <button type="button" className="lk-plain lk-facts-toggle" aria-expanded={facts} onClick={() => setFacts(!facts)}>
            {facts ? 'Hide the facts behind this' : 'Show the facts behind this'}
          </button>
          <p className="lk-muted">
            {pick.confidence.charAt(0).toUpperCase() + pick.confidence.slice(1)} confidence. {chosenFrom(pick)} It picked before hearing your takes, and doesn’t say who to drop.
            {!pick.points && ' This way of picking hasn’t been tested for categories.'}
          </p>
        </div>
      )}
      {adds?.left === 0 && <p className="lk-quiet">You have no adds left this week.</p>}
    </section>
  );
}
