// The numbers behind the points chart. Code on the server computes every point; this file only
// reads them safely and turns them into positions on the page, so it is plain functions with no
// drawing in them (and tests that need no browser).
import type { RunningTotals } from '../api/types';

export interface TeamLine {
  name: string;
  mine: boolean;
  /** Banked points through the end of each day; null on days still to come. */
  actual: (number | null)[];
  /** Banked plus projected points: null before the last banked day, then to the end of the week. */
  projected: (number | null)[];
}

export interface ChartData {
  /** ISO dates, the first being the day before the week starts (every line begins at 0 there). */
  days: string[];
  mine: TeamLine;
  theirs: TeamLine;
}

const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);
const orNull = (value: unknown): number | null => (isNumber(value) ? value : null);

/** Reads the API's series. Anything that isn't a chart this app can draw (an API newer than the
 *  app, a malformed report) gives null, and the screen shows the projected totals without a graph. */
export function readChart(raw: unknown): ChartData | null {
  const chart = raw as Partial<RunningTotals> | null | undefined;
  if (!chart || chart.measure !== 'points' || !Array.isArray(chart.teams) || chart.teams.length !== 2) return null;
  const lines: TeamLine[] = [];
  let days: string[] | null = null;
  for (const team of chart.teams) {
    if (!team || typeof team.name !== 'string' || typeof team.mine !== 'boolean' || !Array.isArray(team.points)) return null;
    if (team.points.length < 2) return null;
    const own = team.points.map((point) => point?.day);
    if (own.some((day) => typeof day !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(day))) return null;
    if (days && (days.length !== own.length || days.some((day, i) => day !== own[i]))) return null;
    days = own as string[];
    lines.push({
      name: team.name,
      mine: team.mine,
      actual: team.points.map((point) => orNull(point.actual)),
      projected: team.points.map((point) => orNull(point.projected)),
    });
  }
  const mine = lines.find((line) => line.mine);
  const theirs = lines.find((line) => !line.mine);
  if (!days || !mine || !theirs) return null;
  if (lines.some((line) => !line.actual.some((v) => v !== null) && !line.projected.some((v) => v !== null))) return null;
  return { days, mine, theirs };
}

/** The last day with banked points: where the week stands. */
export function lastBanked(data: ChartData): number {
  let last = 0;
  data.mine.actual.forEach((value, i) => {
    if (value !== null) last = i;
  });
  return last;
}

/** A team's value on one day, and whether it is banked or only projected. */
export function valueOn(line: TeamLine, index: number): { value: number; banked: boolean } | null {
  const banked = line.actual[index];
  if (banked !== null && banked !== undefined) return { value: banked, banked: true };
  const projected = line.projected[index];
  return projected !== null && projected !== undefined ? { value: projected, banked: false } : null;
}

/** Round halves to the even number (as the card's text does, Python's `:.0f`), thousands
 *  separated, and never "-0". */
export function formatPoints(value: number): string {
  const floor = Math.floor(value);
  const diff = value - floor;
  const rounded = diff < 0.5 ? floor : diff > 0.5 ? floor + 1 : floor % 2 === 0 ? floor : floor + 1;
  return (rounded + 0).toLocaleString('en-US');
}

/** "Mon" for an ISO date, read as the calendar date it is (no time zone moves it). */
export function weekday(day: string, style: 'short' | 'long' = 'short'): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString('en-US', { weekday: style, timeZone: 'UTC' });
}

/** "Thu", or "Thu 25" from the second week of a matchup that began on `start`: ESPN's All-Star
 *  matchup is two weeks, so a weekday alone could be either one. */
export function matchupDay(day: string, start: string, style: 'short' | 'long' = 'short'): string {
  const later = (Date.parse(day) - Date.parse(start)) / 86_400_000 >= 7;
  return later ? `${weekday(day, style)} ${Number(day.slice(8))}` : weekday(day, style);
}

// ------------------------------------------------------------------------------------ geometry

/** The drawing's own units; the SVG scales to the card's width. Room on the left for the point
 *  labels, and on the right for each line's final number. */
export const VIEW: View = { width: 320, height: 190, left: 42, right: 48, top: 10, bottom: 8 };

export interface View {
  width: number;
  height: number;
  left: number;
  right: number;
  top: number;
  bottom: number;
}

const STEPS = [1, 2, 2.5, 5, 10];

/** Round tick values from `min` (never above 0) up past `max`, about `wanted` intervals. */
export function niceTicks(min: number, max: number, wanted = 5): number[] {
  const low = Math.min(min, 0);
  const high = max > low ? max : low + 10;
  const rough = (high - low) / wanted;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const step = (STEPS.find((s) => s * magnitude >= rough) ?? 10) * magnitude;
  const ticks: number[] = [];
  for (let value = Math.floor(low / step) * step; ; value += step) {
    ticks.push(Math.round(value * 1e6) / 1e6);
    if (value >= high - step * 1e-9) break;
  }
  return ticks;
}

export interface Scale {
  x: (index: number) => number;
  y: (value: number) => number;
  ticks: number[];
}

/** Positions for `count` days (the first on the y axis, the last at the right edge of the plot)
 *  and values between the lowest and highest tick. */
export function makeScale(count: number, values: number[], view: View = VIEW, wanted = 5): Scale {
  const ticks = niceTicks(Math.min(0, ...values), Math.max(0, ...values), wanted);
  const low = ticks[0] ?? 0;
  const high = ticks[ticks.length - 1] ?? 1;
  const plotWidth = view.width - view.left - view.right;
  const plotHeight = view.height - view.top - view.bottom;
  return {
    x: (index) => view.left + (count > 1 ? (index * plotWidth) / (count - 1) : 0),
    y: (value) => view.top + plotHeight - ((value - low) / (high - low)) * plotHeight,
    ticks,
  };
}

const round1 = (n: number) => Math.round(n * 10) / 10;

/** An SVG path through the days that have a value, or '' when fewer than two do. */
export function linePath(values: (number | null)[], scale: Scale): string {
  const points = values
    .map((value, i) => (value === null ? null : ([scale.x(i), scale.y(value)] as const)))
    .filter((point) => point !== null);
  if (points.length < 2) return '';
  return points.map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${round1(x)} ${round1(y)}`).join(' ');
}

/** Keeps two labels at least `gap` apart, moving each away from the other by half the shortfall
 *  (the order is kept, and both stay within the plot). Positions are y coordinates, in order. */
export function apart(first: number, second: number, gap: number, view: View = VIEW): [number, number] {
  const top = view.top + 4;
  const bottom = view.height - view.bottom;
  const [upper, lower] = first <= second ? [first, second] : [second, first];
  let a = upper;
  let b = lower;
  if (b - a < gap) {
    const middle = (a + b) / 2;
    a = middle - gap / 2;
    b = middle + gap / 2;
  }
  if (a < top) {
    b += top - a;
    a = top;
  }
  if (b > bottom) {
    a -= b - bottom;
    b = bottom;
  }
  return first <= second ? [a, b] : [b, a];
}

/** The day nearest a touch: `across` is how far along the touch area it landed (0 to 1), and the
 *  area reaches `margin` past each end of the plot. */
export function nearestDay(across: number, count: number, scale: Scale, margin: number): number {
  const last = count - 1;
  const left = scale.x(0);
  const plot = scale.x(last) - left;
  if (plot <= 0) return 0;
  const x = -margin + across * (plot + 2 * margin);
  return Math.max(0, Math.min(last, Math.round((x / plot) * last)));
}
