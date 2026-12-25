import type { GamesLeft as Games } from '../api/types';
import { matchupDay } from '../lib/chart';

/** The games each team can still start, day by day: a block per starting slot filled, the
 *  opponent's as a thin red line under it. Orange is games with no open slot. In a lock-in league
 *  they are the games of starters who hadn't locked when the report was built. `start` is the
 *  matchup's first day. */
export function GamesLeft({ games, start, opponent, lockIn = false }: { games: Games; start: string; opponent: string; lockIn?: boolean }) {
  const { slots, days, mine, theirs } = games;
  // A day can never fill more slots than there are, but the drawing doesn't depend on it.
  const width = Math.max(slots, 1, ...days.map((day) => Math.max(day.mine, day.theirs ?? 0)));
  const dated = days.some((day) => matchupDay(day.day, start).length > 3); // "Thu 25" needs more room
  const known = typeof theirs === 'number';
  const stuck = days.some((day) => day.my_bench > 0);
  return (
    <section className="lk-card" aria-label="Games left">
      <div className="lk-head">
        <h2>Games left</h2>
        <p className="lk-totals">
          <span className="lk-total lk-total-me">
            You <b>{mine}</b>
          </span>
          {known && (
            <span className="lk-total lk-total-them">
              <span className="lk-cut">{opponent}</span> <b>{theirs}</b>
            </span>
          )}
        </p>
      </div>
      {mine === 0 && !theirs ? (
        <p className="lk-quiet">No games left this week.</p>
      ) : (
        <ul className={dated ? 'lk-week lk-week-dated' : 'lk-week'}>
          {days.map((day) => (
            <li key={day.day}>
              <span className="lk-week-day">{matchupDay(day.day, start)}</span>
              <span
                className="lk-slots"
                role="img"
                aria-label={`You ${lockIn ? `have ${day.mine}` : `fill ${day.mine} of ${slots} slots`}${known ? `, ${opponent} ${day.theirs ?? 0}` : ''}`}
                style={{ gridTemplateColumns: `repeat(${width}, minmax(0, 1fr))` }}
              >
                {Array.from({ length: width }, (_, i) => (
                  <span key={i} className={i >= width - day.mine ? 'lk-slot lk-slot-on' : 'lk-slot'} />
                ))}
                {known &&
                  Array.from({ length: width }, (_, i) => (
                    <span key={`them-${i}`} className={i >= width - (day.theirs ?? 0) ? 'lk-their-slot lk-their-slot-on' : 'lk-their-slot'} />
                  ))}
              </span>
              <span className="lk-week-mine" aria-hidden="true">
                {day.mine}
              </span>
              {/* Read out, unlike the counts beside it: the blocks don't say it. */}
              <span className="lk-week-stuck">
                {day.my_bench > 0 && (
                  <>
                    +{day.my_bench}
                    <span className="sr-only"> with no open slot</span>
                  </>
                )}
              </span>
              <span className="lk-week-theirs" aria-hidden="true">
                {known ? (day.theirs ?? 0) : ''}
              </span>
            </li>
          ))}
        </ul>
      )}
      {lockIn && <p className="lk-muted">Starters who hadn’t locked when this report was built.</p>}
      {stuck && (
        <p className="lk-key">
          <span className="lk-week-stuck">+1</span> A player with a game but no open slot
        </p>
      )}
    </section>
  );
}
