import type { Card, GameDay, League, Me, ReportDocument, ReportsOut } from '../api/types';
import type { EspnIds } from '../lib/players';
import { formatDay, formatTime, freshness, todayIn } from '../lib/freshness';
import { CardView } from './CardView';
import { LockControl, lockTargetOf, type LockActions } from './LockControl';
import { HeadToHead, headToHeadRowsOf, opponentNameOf } from './HeadToHead';
import { OpponentLocks } from './OpponentLocks';
import { FreshnessBanner } from './FreshnessBanner';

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

interface SectionProps {
  league: League | null;
  report: ReportDocument | null;
  forDate: string | null;
  timeZone: string;
  espnIds: EspnIds;
  lockActions?: LockActions;
}

function LeagueSection({ league, report, forDate, timeZone, espnIds, lockActions }: SectionProps) {
  const name = league?.name ?? 'League';
  const details = [league ? leagueType(league) : '', report ? `Built ${formatTime(report.generated_at, timeZone)}` : '']
    .filter(Boolean)
    .join(' · ');
  return (
    <section className="league" aria-label={name}>
      <h2 className="league-name">{name}</h2>
      {details && <p className="muted">{details}</p>}
      {report === null ? (
        <p className="card card-plain">
          No report was built for this league{forDate ? ` for ${formatDay(forDate)}` : ''}.
        </p>
      ) : (
        <ReportCards report={report} cards={report.cards} espnIds={espnIds} lockActions={lockActions} />
      )}
    </section>
  );
}

interface CardsProps {
  report: ReportDocument;
  /** Which of the report's cards to draw: all of them, or the ones a screen has no place for. */
  cards: Card[];
  espnIds: EspnIds;
  lockActions?: LockActions;
}

/** A report's cards, one after another, with the buttons that belong under them. */
export function ReportCards({ report, cards, espnIds, lockActions }: CardsProps) {
  if (cards.length === 0) return <p className="muted">This report has no cards.</p>;
  return cards.map((card) => {
    const target = lockActions ? lockTargetOf(card, report.league_id) : null;
    // Not gated on lockActions: the head-to-head view is read-only, so it also shows on older
    // reports and in the weekly overview. Unreadable rows leave the card's bullets showing.
    const rows = headToHeadRowsOf(card);
    if (rows) {
      return (
        <CardView key={card.id} card={card} childrenReplaceItems>
          <HeadToHead rows={rows} opponent={opponentNameOf(card)} />
        </CardView>
      );
    }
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

/** When today's games start: one line above every league, since the schedule is the same for all
 *  of them. Only the time, in the user's zone. Shown only when the reports are today's (an older
 *  report's games are over, and the banner already says today's isn't built), and not at all when
 *  the API sent no schedule (an older API, or the weekly overview): nothing rather than a guess. */
function FirstGame({ games, today, timeZone }: { games: GameDay | null | undefined; today: string; timeZone: string }) {
  if (!games || games.day !== today) return null;
  if (games.games === 0) return <p className="first-game">No NBA games today.</p>;
  const time = games.first_tip_utc ? formatTime(games.first_tip_utc, timeZone, { zoneName: true }) : '';
  if (!time) return null;
  return <p className="first-game">First game today: {time}</p>;
}

interface ReportsViewProps {
  reports: ReportsOut;
  me: Me;
  now: Date;
  /** The user's locks and how to record or undo one. Without it the lock cards have no button
   *  (the weekly view never has one). */
  lockActions?: LockActions;
}

/** One section per league, one card per decision. A league the user has but the report lacks is
 *  still shown, saying no report was built, so a league that failed overnight isn't invisible. */
export function ReportsView({ reports, me, now, lockActions }: ReportsViewProps) {
  const today = todayIn(me.timezone, now);
  const state = freshness(reports.for_date, today);
  // Missing from an API older than this app: every player then shows their initials.
  const espnIds: EspnIds = reports.espn_ids ?? {};
  const byLeague = new Map(reports.reports.map((report) => [report.league_id, report]));
  const known = new Set(me.leagues.map((league) => league.id));
  const unknown = reports.reports.filter((report) => !known.has(report.league_id));

  return (
    <>
      <FreshnessBanner freshness={state} />
      <FirstGame games={reports.games} today={today} timeZone={me.timezone} />
      {me.leagues.map((league) => (
        <LeagueSection
          key={league.id}
          league={league}
          report={byLeague.get(league.id) ?? null}
          forDate={reports.for_date}
          timeZone={me.timezone}
          espnIds={espnIds}
          lockActions={lockActions}
        />
      ))}
      {unknown.map((report) => (
        <LeagueSection
          key={report.id}
          league={null}
          report={report}
          forDate={reports.for_date}
          timeZone={me.timezone}
          espnIds={espnIds}
        />
      ))}
    </>
  );
}
