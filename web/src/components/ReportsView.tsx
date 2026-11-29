import type { GameDay, League, Me, ReportDocument, ReportsOut } from '../api/types';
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

interface SectionProps {
  league: League | null;
  report: ReportDocument | null;
  forDate: string | null;
  timeZone: string;
  lockActions?: LockActions;
}

function LeagueSection({ league, report, forDate, timeZone, lockActions }: SectionProps) {
  const name = league?.name ?? 'League';
  const details = [league ? platformLabel(league.platform) : '', report ? `Built ${formatTime(report.generated_at, timeZone)}` : '']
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
      ) : report.cards.length === 0 ? (
        <p className="muted">This report has no cards.</p>
      ) : (
        report.cards.map((card) => {
          const target = lockActions && report ? lockTargetOf(card, report.league_id) : null;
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
            <CardView key={card.id} card={card}>
              {target && lockActions && <LockControl target={target} actions={lockActions} />}
              {lockActions && card.kind === 'opponent_locks' && (
                <OpponentLocks card={card} leagueId={report.league_id} actions={lockActions} />
              )}
            </CardView>
          );
        })
      )}
    </section>
  );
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
        />
      ))}
    </>
  );
}
