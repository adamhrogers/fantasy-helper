import { describe, expect, it } from 'vitest';
import { runningTotals } from '../test-fixtures';
import { apart, dayLabel, formatPoints, lastBanked, linePath, makeScale, niceTicks, readChart, valueOn, VIEW, weekday } from './chart';

describe('readChart', () => {
  it('reads the API’s series into two lines on the same days', () => {
    const data = readChart(runningTotals());
    expect(data?.days).toHaveLength(8);
    expect(data?.mine.name).toBe('Me');
    expect(data?.theirs.name).toBe('Rivals');
    expect(data?.mine.actual).toEqual([0, 44, 82, 150, null, null, null, null]);
    expect(data?.mine.projected).toEqual([null, null, null, 150, 187, 224, 224, 224]);
  });

  it.each([
    ['nothing', undefined],
    ['null', null],
    ['a chart of another kind', { ...runningTotals(), measure: 'categories' }],
    ['one team', { ...runningTotals(), teams: runningTotals().teams.slice(0, 1) }],
    ['two teams that are both mine', (() => {
      const chart = runningTotals();
      return { ...chart, teams: chart.teams.map((team) => ({ ...team, mine: true })) };
    })()],
    ['teams on different days', (() => {
      const chart = runningTotals();
      const [first, second] = chart.teams;
      return { ...chart, teams: [first, { ...second, points: second!.points.slice(1) }] };
    })()],
    ['a day that is not a date', (() => {
      const chart = runningTotals();
      const [first, second] = chart.teams;
      return { ...chart, teams: [{ ...first, points: first!.points.map((p) => ({ ...p, day: 'Monday' })) }, second] };
    })()],
    ['a line with no points', (() => {
      const chart = runningTotals();
      return { ...chart, teams: chart.teams.map((team) => ({ ...team, points: [] })) };
    })()],
    ['a line with no numbers', (() => {
      const chart = runningTotals();
      return { ...chart, teams: chart.teams.map((team) => ({ ...team, points: team.points.map((p) => ({ day: p.day })) })) };
    })()],
  ])('gives nothing for %s, so the card shows its text without a chart', (_, raw) => {
    expect(readChart(raw)).toBeNull();
  });

  it('treats a number that is not finite as missing', () => {
    const chart = runningTotals();
    const [first, second] = chart.teams;
    const points = first!.points.map((p, i) => (i === 2 ? { ...p, actual: Number.NaN } : p));
    const data = readChart({ ...chart, teams: [{ ...first, points }, second] });
    expect(data?.mine.actual[2]).toBeNull();
  });
});

describe('where the week stands', () => {
  it('is the last day with banked points', () => {
    expect(lastBanked(readChart(runningTotals())!)).toBe(3);
  });

  it('gives a day’s banked value before its projection', () => {
    const data = readChart(runningTotals())!;
    expect(valueOn(data.mine, 3)).toEqual({ value: 150, banked: true }); // the day the dotted line starts
    expect(valueOn(data.mine, 4)).toEqual({ value: 187, banked: false });
    expect(valueOn(data.mine, 99)).toBeNull();
  });
});

describe('formatting', () => {
  it('rounds, separates thousands and never shows a negative zero', () => {
    expect(formatPoints(1234.6)).toBe('1,235');
    expect(formatPoints(-0.4)).toBe('0');
    expect(formatPoints(0)).toBe('0');
    expect(formatPoints(-0.5)).toBe('0');
    expect(formatPoints(-0)).toBe('0');
  });

  it('rounds halves to the even number, like the card’s text', () => {
    expect(formatPoints(224.5)).toBe('224');
    expect(formatPoints(225.5)).toBe('226');
    expect(formatPoints(225.46)).toBe('225');
    expect(formatPoints(-1.5)).toBe('-2');
    expect(formatPoints(1234.5)).toBe('1,234');
  });

  it('names a calendar date’s weekday without a time zone moving it', () => {
    expect(weekday('2026-11-02')).toBe('Mon');
    expect(weekday('2026-11-01', 'long')).toBe('Sunday');
    expect(dayLabel('2026-11-02')).toBe('Mon, Nov 2');
  });
});

describe('niceTicks', () => {
  it('starts at 0 and runs past the largest value in round steps', () => {
    expect(niceTicks(0, 224)).toEqual([0, 50, 100, 150, 200, 250]);
    expect(niceTicks(0, 2900)).toEqual([0, 1000, 2000, 3000]);
    expect(niceTicks(0, 9)).toEqual([0, 2, 4, 6, 8, 10]);
  });

  it('has a range even when every value is zero', () => {
    const ticks = niceTicks(0, 0);
    expect(ticks[0]).toBe(0);
    expect(ticks[ticks.length - 1]).toBeGreaterThan(0);
  });

  it('keeps a negative total on the chart', () => {
    const ticks = niceTicks(-35, 120);
    expect(ticks[0]).toBeLessThanOrEqual(-35);
    expect(ticks[ticks.length - 1]).toBeGreaterThanOrEqual(120);
  });
});

describe('the scale', () => {
  it('puts the first day on the y axis and the last at the right edge of the plot', () => {
    const scale = makeScale(8, [0, 224]);
    expect(scale.x(0)).toBe(VIEW.left);
    expect(scale.x(7)).toBe(VIEW.width - VIEW.right);
  });

  it('puts 0 on the baseline and the top tick at the top', () => {
    const scale = makeScale(8, [0, 224]);
    expect(scale.y(0)).toBe(VIEW.height - VIEW.bottom);
    expect(scale.y(scale.ticks[scale.ticks.length - 1]!)).toBe(VIEW.top);
  });
});

describe('linePath', () => {
  const scale = makeScale(8, [0, 224]);

  it('runs through the days that have a value and no others', () => {
    const data = readChart(runningTotals())!;
    const solid = linePath(data.mine.actual, scale);
    const dotted = linePath(data.mine.projected, scale);
    expect(solid.match(/[ML]/g)).toHaveLength(4); // the origin and Monday to Wednesday
    expect(dotted.match(/[ML]/g)).toHaveLength(5); // Wednesday to Sunday
    // They meet at Wednesday: the end of the solid line is the start of the dotted one.
    expect(solid.split(' L').pop()).toBe(dotted.replace(/^M/, '').split(' L')[0]);
  });

  it('draws nothing for a single point', () => {
    expect(linePath([null, 5, null], scale)).toBe('');
  });
});

describe('apart', () => {
  it('leaves labels that already have room where they are', () => {
    expect(apart(60, 100, 14)).toEqual([60, 100]);
  });

  it('moves two close labels away from each other, keeping their order', () => {
    const [a, b] = apart(100, 104, 14);
    expect(b - a).toBeCloseTo(14);
    expect(a).toBeLessThan(100);
    expect(b).toBeGreaterThan(104);
    const [c, d] = apart(104, 100, 14); // the first label is the lower one
    expect(c).toBeGreaterThan(d);
  });

  it('keeps both labels on the chart', () => {
    const [top] = apart(VIEW.top, VIEW.top, 14);
    expect(top).toBeGreaterThanOrEqual(VIEW.top);
    const [, bottom] = apart(VIEW.height, VIEW.height, 14);
    expect(bottom).toBeLessThanOrEqual(VIEW.height);
  });
});
