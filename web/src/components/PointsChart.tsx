import { useMemo, useState, type KeyboardEvent, type PointerEvent } from 'react';
import type { RunningTotals } from '../api/types';
import {
  apart,
  dayLabel,
  formatPoints,
  lastBanked,
  linePath,
  makeScale,
  readChart,
  valueOn,
  VIEW,
  weekday,
  type TeamLine,
} from '../lib/chart';

// Two teams' running points over the matchup week: a solid line for the points banked so far,
// then a dotted one for the projection to Sunday. Both begin at 0 on the day before the week
// (the Sunday), so they start at the origin. Every number was computed by the server; this only
// draws it, and gives the same numbers as a table.
//
// Blue is the user's team and red the opponent's, in both light and dark; the names ride in the
// legend and at the end of each line, so color is never the only thing telling them apart.

const WIDTH = VIEW.width;
const HIT_MARGIN = 10; // the touch area reaches this far past each end of the plot

function Swatch({ side, banked }: { side: 'me' | 'them'; banked: boolean }) {
  return <span className={`chart-swatch chart-swatch-${side}${banked ? '' : ' chart-swatch-dotted'}`} aria-hidden="true" />;
}

function teamName(line: TeamLine): string {
  return line.mine ? 'You' : line.name;
}

export function PointsChart({ chart }: { chart: RunningTotals }) {
  const data = useMemo(() => readChart(chart), [chart]);
  const [picked, setPicked] = useState<number | null>(null);
  if (!data) return null;

  const { days, mine, theirs } = data;
  const last = days.length - 1;
  // The day shown first: where the week stands, or on a Monday morning (nothing banked yet)
  // where it is heading.
  const standing = lastBanked(data) > 0 ? lastBanked(data) : last;
  const selected = Math.min(picked ?? standing, last);
  const values = [...mine.actual, ...mine.projected, ...theirs.actual, ...theirs.projected].filter((v): v is number => v !== null);
  const scale = makeScale(days.length, values);
  const plotLeft = scale.x(0);
  const plotRight = scale.x(last);
  const baseline = scale.y(scale.ticks[0] ?? 0);
  const dayWidth = last > 0 ? scale.x(1) - scale.x(0) : plotRight - plotLeft; // a day's share of the axis

  const sides = [
    { line: mine, side: 'me' as const },
    { line: theirs, side: 'them' as const },
  ];
  const ends = sides.map(({ line }) => valueOn(line, last)?.value ?? 0);
  const [myLabelY, theirLabelY] = apart(scale.y(ends[0] ?? 0), scale.y(ends[1] ?? 0), 14);
  const labelY = [myLabelY, theirLabelY];

  const summary =
    `Running points for the week, starting at 0. ` +
    sides
      .map(({ line }) => {
        const banked = lastBanked(data);
        const now = valueOn(line, banked);
        const end = valueOn(line, last);
        // The origin (index 0) is always banked, at zero: only it banked means nothing yet.
        const through =
          now && banked > 0
            ? `${formatPoints(now.value)} through ${weekday(days[banked] ?? '', 'long')}`
            : 'nothing banked yet';
        return `${teamName(line)}: ${through}, projected ${end ? formatPoints(end.value) : 'unknown'} by ${weekday(days[last] ?? '', 'long')}.`;
      })
      .join(' ');

  // Dragging a finger (or moving a mouse) across the plot picks the nearest day.
  const pick = (event: PointerEvent<SVGRectElement>) => {
    if (event.pointerType !== 'mouse' && event.buttons === 0 && event.type === 'pointermove') return;
    const box = event.currentTarget.getBoundingClientRect();
    if (box.width <= 0) return;
    const across = (event.clientX - box.left) / box.width; // 0 to 1 over the hit area
    const x = plotLeft - HIT_MARGIN + across * (plotRight - plotLeft + 2 * HIT_MARGIN);
    setPicked(Math.max(0, Math.min(last, Math.round(((x - plotLeft) / (plotRight - plotLeft)) * last))));
  };
  const step = (event: KeyboardEvent<HTMLDivElement>) => {
    const move = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (move === 0) return;
    event.preventDefault();
    const next = Math.max(0, Math.min(last, selected + move));
    setPicked(next);
    event.currentTarget.querySelectorAll<HTMLButtonElement>('.chart-day')[next]?.focus();
  };

  const mineOnDay = valueOn(mine, selected);
  const when =
    selected === 0
      ? 'Start of the week'
      : `${weekday(days[selected] ?? '', 'long')} · ${mineOnDay?.banked === false ? 'projected' : 'banked'}`;

  return (
    <figure className="chart">
      <svg
        className="chart-svg"
        viewBox={`0 0 ${WIDTH} ${VIEW.height}`}
        role="img"
        aria-label={summary}
      >
        {scale.ticks.map((tick) => (
          <g key={tick}>
            <line className="chart-grid" x1={plotLeft} x2={plotRight} y1={scale.y(tick)} y2={scale.y(tick)} />
            <text className="chart-tick" x={plotLeft - 6} y={scale.y(tick) + 4} textAnchor="end">
              {formatPoints(tick)}
            </text>
          </g>
        ))}
        <line className="chart-axis" x1={plotLeft} x2={plotLeft} y1={scale.y(scale.ticks[scale.ticks.length - 1] ?? 0)} y2={baseline} />
        <line className="chart-axis" x1={plotLeft} x2={plotRight} y1={baseline} y2={baseline} />

        <line className="chart-cursor" x1={scale.x(selected)} x2={scale.x(selected)} y1={VIEW.top} y2={baseline} />

        {sides.map(({ line, side }) => (
          <g key={side}>
            <path className={`chart-line chart-line-${side}`} d={linePath(line.actual, scale)} />
            <path className={`chart-line chart-line-${side} chart-line-dotted`} d={linePath(line.projected, scale)} />
          </g>
        ))}

        {sides.map(({ line, side }, index) => {
          const end = valueOn(line, last);
          const here = valueOn(line, selected);
          return (
            <g key={side}>
              {here && <circle className={`chart-dot chart-dot-${side}`} cx={scale.x(selected)} cy={scale.y(here.value)} r={4} />}
              {end && selected !== last && <circle className={`chart-dot chart-dot-${side}`} cx={plotRight} cy={scale.y(end.value)} r={4} />}
              {end && (
                <text className="chart-end-label" x={plotRight + 8} y={(labelY[index] ?? scale.y(end.value)) + 4}>
                  {formatPoints(end.value)}
                </text>
              )}
            </g>
          );
        })}

        <rect
          className="chart-hit"
          x={plotLeft - HIT_MARGIN}
          y={0}
          width={plotRight - plotLeft + 2 * HIT_MARGIN}
          height={VIEW.height}
          onPointerDown={pick}
          onPointerMove={pick}
        />
      </svg>

      <div className="chart-days" role="group" aria-label="Pick a day" onKeyDown={step}>
        {days.map((day, index) => (
          <button
            key={day}
            type="button"
            className="chart-day"
            aria-pressed={index === selected}
            aria-label={index === 0 ? `${dayLabel(day)}, start` : dayLabel(day)}
            style={{ left: `${(scale.x(index) / WIDTH) * 100}%`, width: `${(dayWidth / WIDTH) * 100}%` }}
            onClick={() => setPicked(index)}
          >
            {weekday(day)}
          </button>
        ))}
      </div>

      <div className="chart-readout" aria-live="polite">
        <p className="chart-when">{when}</p>
        <ul className="chart-legend">
          {sides.map(({ line, side }) => {
            const here = valueOn(line, selected);
            return (
              <li key={side}>
                <Swatch side={side} banked={here?.banked ?? true} />
                <span className="chart-name">{teamName(line)}</span>
                <span className="chart-value">{here ? formatPoints(here.value) : '–'}</span>
              </li>
            );
          })}
        </ul>
      </div>

      <p className="chart-key">Solid is points banked so far. Dotted is the projection for the games left.</p>

      <details className="chart-table">
        <summary>Show the numbers</summary>
        <table>
          <caption className="sr-only">Running points at the end of each day</caption>
          <thead>
            <tr>
              <th scope="col">Day</th>
              <th scope="col">{teamName(mine)}</th>
              <th scope="col">{teamName(theirs)}</th>
            </tr>
          </thead>
          <tbody>
            {days.map((day, index) => (
              <tr key={day}>
                <th scope="row">{index === 0 ? `${dayLabel(day)} (start)` : dayLabel(day)}</th>
                {[mine, theirs].map((line) => {
                  const here = valueOn(line, index);
                  return (
                    <td key={line.mine ? 'me' : 'them'}>
                      {here ? formatPoints(here.value) : '–'}
                      {here && !here.banked ? <span className="chart-projected"> projected</span> : null}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
