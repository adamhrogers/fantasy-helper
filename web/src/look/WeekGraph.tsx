import { useMemo, useState, type KeyboardEvent, type PointerEvent } from 'react';
import type { LeagueScreen, RunningTotals } from '../api/types';
import {
  apart,
  formatPoints,
  lastBanked,
  linePath,
  makeScale,
  nearestDay,
  readChart,
  valueOn,
  weekday,
  type ChartData,
  type View,
} from '../lib/chart';
import { percent } from '../lib/screen';

// The matchup at the top of a points league: both teams' points over the week, solid for the points
// so far and dotted for the projection, with the chosen day's numbers above and the chance to win
// below. Blue is the user and red the opponent everywhere in the new look.

const GRAPH: View = { width: 358, height: 190, left: 6, right: 46, top: 14, bottom: 8 };
const HIT_MARGIN = 6;

function Numbers({ mine, theirs, opponent, when }: { mine: number | null; theirs: number | null; opponent: string; when: string }) {
  const show = (value: number | null) => (value === null ? '–' : formatPoints(value));
  return (
    <div className="lk-score" role="group" aria-label="Points" aria-live="polite">
      <p className="lk-side lk-side-me">
        <span className="lk-side-name">You</span> <b>{show(mine)}</b>
      </p>
      <p className="lk-when">{when}</p>
      <p className="lk-side lk-side-them">
        <span className="lk-side-name">{opponent}</span> <b>{show(theirs)}</b>
      </p>
    </div>
  );
}

function Graph({ data, opponent }: { data: ChartData; opponent: string }) {
  const [picked, setPicked] = useState<number | null>(null);
  const { days, mine, theirs } = data;
  const last = days.length - 1;
  const banked = lastBanked(data);
  // The day shown first: where the week stands, or before any points where it is heading.
  const standing = banked > 0 ? banked : last;
  const day = Math.min(picked ?? standing, last);
  const values = [mine, theirs].flatMap((line) => [...line.actual, ...line.projected]).filter((v): v is number => v !== null);
  const scale = makeScale(days.length, values, GRAPH, 4);
  const right = scale.x(last);
  const bottom = scale.y(scale.ticks[0] ?? 0);
  const step = last > 0 ? scale.x(1) - scale.x(0) : right;
  const sides = [
    { line: theirs, side: 'them' },
    { line: mine, side: 'me' }, // drawn last, so the user's line is on top where they cross
  ];
  const [theirEnd, myEnd] = [valueOn(theirs, last), valueOn(mine, last)];
  const labelY = apart(scale.y(theirEnd?.value ?? 0), scale.y(myEnd?.value ?? 0), 17, GRAPH);

  const mineHere = valueOn(mine, day);
  const name = weekday(days[day] ?? '');
  const when = day === 0 ? 'Start of the week' : !mineHere?.banked ? `${name}, projected` : day === banked ? `${name}, so far` : name;

  const pick = (event: PointerEvent<SVGRectElement>) => {
    // A mouse moving over the graph picks a day, and so does a finger dragged along it.
    if (event.pointerType !== 'mouse' && event.buttons === 0 && event.type === 'pointermove') return;
    const box = event.currentTarget.getBoundingClientRect();
    if (box.width > 0) setPicked(nearestDay((event.clientX - box.left) / box.width, days.length, scale, HIT_MARGIN));
  };
  const arrow = (event: KeyboardEvent<HTMLDivElement>) => {
    const move = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (move === 0) return;
    event.preventDefault();
    const next = Math.max(0, Math.min(last, day + move));
    setPicked(next);
    event.currentTarget.querySelectorAll('button')[next]?.focus();
  };

  const summary = [
    { who: 'You', line: mine },
    { who: opponent, line: theirs },
  ]
    .map(({ who, line }) => {
      const end = valueOn(line, last);
      const now = banked > 0 ? `${formatPoints(valueOn(line, banked)?.value ?? 0)} so far, ` : '';
      return `${who}: ${now}projected ${end ? formatPoints(end.value) : 'unknown'}.`;
    })
    .join(' ');

  return (
    <>
      <Numbers mine={mineHere?.value ?? null} theirs={valueOn(theirs, day)?.value ?? null} opponent={opponent} when={when} />
      <div>
        <svg className="lk-graph" viewBox={`0 0 ${GRAPH.width} ${GRAPH.height}`} role="img" aria-label={`Points over the week. ${summary}`}>
          {scale.ticks.slice(1).map((tick) => (
            <g key={tick}>
              <line className="lk-grid" x1={GRAPH.left} x2={right} y1={scale.y(tick)} y2={scale.y(tick)} />
              <text className="lk-tick" x={GRAPH.left} y={scale.y(tick) - 4}>
                {formatPoints(tick)}
              </text>
            </g>
          ))}
          <line className="lk-cursor" x1={scale.x(day)} x2={scale.x(day)} y1={4} y2={bottom} />
          {sides.map(({ line, side }) => (
            <g key={side} className={`lk-line-${side}`}>
              <path className="lk-line" d={linePath(line.actual, scale)} />
              <path className="lk-line lk-line-dotted" d={linePath(line.projected, scale)} />
            </g>
          ))}
          {sides.map(({ line, side }, i) => {
            const here = valueOn(line, day);
            const end = valueOn(line, last);
            return (
              <g key={side} className={`lk-line-${side}`}>
                {here && <circle className="lk-dot" cx={scale.x(day)} cy={scale.y(here.value)} r={side === 'me' ? 6 : 5} />}
                {end && (
                  <text className="lk-end" x={right + 7} y={(labelY[i] ?? 0) + 5}>
                    {formatPoints(end.value)}
                  </text>
                )}
              </g>
            );
          })}
          <rect
            className="lk-hit"
            x={scale.x(0) - HIT_MARGIN}
            y={0}
            width={right - scale.x(0) + 2 * HIT_MARGIN}
            height={GRAPH.height}
            onPointerDown={pick}
            onPointerMove={pick}
          />
        </svg>
        {/* A matchup over the All-Star break is longer than a week: one letter a day still fits. */}
        <div className="lk-days" role="group" aria-label="Pick a day" onKeyDown={arrow}>
          {days.map((iso, i) => (
            <button
              key={iso}
              type="button"
              className="lk-plain lk-day"
              aria-pressed={i === day}
              aria-label={i === 0 ? 'Start of the week' : weekday(iso, 'long')}
              style={{ left: `${(scale.x(i) / GRAPH.width) * 100}%`, width: `${(step / GRAPH.width) * 100}%` }}
              onClick={() => setPicked(i)}
            >
              {i === 0 ? '0' : days.length > 9 ? weekday(iso).charAt(0) : weekday(iso)}
            </button>
          ))}
        </div>
      </div>
      {banked === 0 && <p className="lk-quiet">No points yet this week.</p>}
    </>
  );
}

function WinBar({ chance }: { chance: number }) {
  const text = percent(chance);
  return (
    <div className="lk-win" role="img" aria-label={`${text} chance to win`}>
      <span className="lk-win-bar">
        <span style={{ width: `${chance * 100}%` }} />
      </span>
      <b>{text}</b>
      <span className="lk-muted">to win</span>
    </div>
  );
}

/** The matchup card. Without a day by day graph (a league that sets one lineup a week, or a week
 *  with a day missing) it is the two projected totals, and with no opponent one short line. */
export function WeekGraph({ screen }: { screen: LeagueScreen }) {
  const totals: RunningTotals | null | undefined = screen.totals;
  const data = useMemo(() => readChart(totals), [totals]);
  const { matchup } = screen;
  const opponent = screen.opponent ?? data?.theirs.name ?? matchup?.opponent ?? 'Opponent';
  const chance = matchup?.win_probability;
  return (
    <section className="lk-card" aria-label="Matchup">
      {data ? (
        <Graph data={data} opponent={opponent} />
      ) : matchup ? (
        <Numbers mine={matchup.my_points} theirs={matchup.their_points} opponent={opponent} when="Projected" />
      ) : (
        <p className="lk-quiet">No matchup to show this week.</p>
      )}
      {typeof chance === 'number' && <WinBar chance={chance} />}
    </section>
  );
}
