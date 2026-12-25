import type { Card, League, ReportDocument } from '../api/types';
import type { EspnIds } from '../lib/players';
import { CardView } from './CardView';
import { LockControl, lockTargetOf, type LockActions } from './LockControl';
import { OpponentLocks } from './OpponentLocks';

const PLATFORMS: Record<string, string> = { espn: 'ESPN', sleeper: 'Sleeper' };

function platformLabel(platform: string): string {
  if (Object.hasOwn(PLATFORMS, platform)) return PLATFORMS[platform] ?? platform;
  return platform ? platform.charAt(0).toUpperCase() + platform.slice(1) : '';
}

const FORMATS: Record<string, string> = { points: 'Points', categories: 'Categories', lock_in: 'Lock-In' };

/** What kind of league it is, under its own name: "ESPN Points", "Sleeper Lock-In". Only the
 *  platform when the API sent no format (an older API, or a league whose rules aren't loaded yet)
 *  or one this app doesn't know. */
export function leagueType(league: League): string {
  const format: unknown = league.format;
  const known = typeof format === 'string' && Object.hasOwn(FORMATS, format) ? FORMATS[format] : '';
  return [platformLabel(league.platform), known].filter(Boolean).join(' ');
}

interface CardsProps {
  report: ReportDocument;
  /** Which of the report's cards to draw: all of them, or the ones a screen has no place for. */
  cards: Card[];
  espnIds: EspnIds;
  /** The user's locks and how to record or undo one. Without it the lock cards have no button. */
  lockActions?: LockActions;
}

/** A report's cards, one after another, with the buttons that belong under them. */
export function ReportCards({ report, cards, espnIds, lockActions }: CardsProps) {
  if (cards.length === 0) return <p className="muted">This report has no cards.</p>;
  return cards.map((card) => {
    const target = lockActions ? lockTargetOf(card, report.league_id) : null;
    return (
      <CardView key={card.id} card={card} espnIds={espnIds}>
        {target && lockActions && <LockControl target={target} actions={lockActions} />}
        {lockActions && card.kind === 'opponent_locks' && (
          <OpponentLocks card={card} leagueId={report.league_id} actions={lockActions} espnIds={espnIds} />
        )}
      </CardView>
    );
  });
}
