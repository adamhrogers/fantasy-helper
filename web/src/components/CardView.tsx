import type { ReactNode } from 'react';
import type { Card } from '../api/types';
import { playersOf, type EspnIds } from '../lib/players';
import { PlayerPhoto } from './PlayerPhoto';
import { PointsChart } from './PointsChart';

// A small label for the kinds the app knows. A kind it doesn't know (the API may add some before
// this app is updated) renders as a plain card: same title, body, bullets and reason, no label.
// Rendering stays generic on purpose: a report is its cards, and nothing here depends on which
// cards exist.
// Typed against the API's own list of kinds (generated from its schema), so a kind added or renamed
// there shows up here as a type error instead of an unlabeled card.
const KIND_LABELS: Record<Card['kind'], string> = {
  move: 'Move',
  lock_or_pass: 'Lock or pass',
  signal: 'Signal',
  recap: 'Recap',
  league_moves: 'League moves',
  news: 'News',
  matchup: 'Matchup',
  self_review: 'Self-review',
  report_card: 'Report card',
  opponent_locks: 'Opponent locks',
  head_to_head: 'Head to head',
};

export function kindLabel(kind: string): string | null {
  return Object.hasOwn(KIND_LABELS, kind) ? KIND_LABELS[kind as Card['kind']] : null;
}

/** A card's bullet lines. A report saved before cards had them, or sent by an API older than this
 *  app, has none: the field is missing there, so it is read defensively, whatever the type says. */
export function itemsOf(card: Card): string[] {
  const items: unknown = (card as { items?: unknown }).items;
  return Array.isArray(items) ? items.filter((item): item is string => typeof item === 'string' && item !== '') : [];
}

/** `children` is whatever the screen wants under the card (a button, say): the card itself stays
 *  a plain rendering of its content, and nothing here knows which cards have something under them.
 *  With `childrenReplaceItems` the children are drawn where the bullets would be, and the bullets
 *  are not: the screen has a richer drawing of the same lines, so they must not show twice. */
export function CardView({
  card,
  children,
  childrenReplaceItems = false,
  espnIds = {},
}: {
  card: Card;
  children?: ReactNode;
  childrenReplaceItems?: boolean;
  /** ESPN's number for each player, for the photos beside the title. */
  espnIds?: EspnIds;
}) {
  const label = kindLabel(card.kind);
  const items = childrenReplaceItems ? [] : itemsOf(card);
  const players = playersOf(card);
  const title = <h3 className="card-title">{card.title}</h3>;
  return (
    <article className="card" data-kind={card.kind}>
      {label && <p className="card-kind">{label}</p>}
      {players.length > 0 ? (
        <div className="card-head">
          <span className="photos">
            {players.map((player) => (
              <PlayerPhoto key={player.id} player={player} espnId={espnIds[player.id]} />
            ))}
          </span>
          {title}
        </div>
      ) : (
        title
      )}
      {card.body && <p className="card-body">{card.body}</p>}
      {childrenReplaceItems && children}
      {items.length > 0 && (
        <ul className="card-items">
          {items.map((item, index) => (
            <li key={index}>{item}</li>
          ))}
        </ul>
      )}
      {card.chart && <PointsChart chart={card.chart} />}
      {card.reason && <p className="card-reason">{card.reason}</p>}
      {!childrenReplaceItems && children}
    </article>
  );
}
