import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { runningTotals } from '../test-fixtures';
import { PointsChart } from './PointsChart';

describe('PointsChart', () => {
  it('says in words where each team stands and where it is heading', () => {
    render(<PointsChart chart={runningTotals()} />);
    const chart = screen.getByRole('img');
    expect(chart).toHaveAccessibleName(
      'Running points for the week, starting at 0. ' +
        'You: 150 through Wednesday, projected 224 by Sunday. ' +
        'Rivals: 133 through Wednesday, projected 211 by Sunday.',
    );
  });

  it('says nothing is banked yet on a Monday morning, when only the origin is banked', () => {
    const days = ['2026-11-01', '2026-11-02', '2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06', '2026-11-07', '2026-11-08'];
    const line = (name: string, mine: boolean, ahead: number[]) => ({
      name,
      mine,
      points: days.map((day, i) => ({ day, actual: i === 0 ? 0 : null, projected: i === 0 ? 0 : ahead[i - 1] })),
    });
    const monday = runningTotals({
      teams: [line('Me', true, [30, 60, 90, 120, 150, 180, 210]), line('Rivals', false, [25, 50, 75, 100, 125, 150, 175])],
    });
    render(<PointsChart chart={monday} />);
    expect(screen.getByRole('img')).toHaveAccessibleName(
      'Running points for the week, starting at 0. ' +
        'You: nothing banked yet, projected 210 by Sunday. ' +
        'Rivals: nothing banked yet, projected 175 by Sunday.',
    );
  });

  it('draws each team a solid line to Wednesday and a dotted one on to Sunday', () => {
    const { container } = render(<PointsChart chart={runningTotals()} />);
    const lines = (side: string) => Array.from(container.querySelectorAll(`.chart-line-${side}`));
    for (const side of ['me', 'them']) {
      const [solid, dotted] = lines(side);
      expect(solid).not.toHaveClass('chart-line-dotted');
      expect(dotted).toHaveClass('chart-line-dotted');
      expect(solid?.getAttribute('d')?.match(/[ML]/g)).toHaveLength(4);
      expect(dotted?.getAttribute('d')?.match(/[ML]/g)).toHaveLength(5);
    }
  });

  it('starts every line at zero on the Sunday before the week', () => {
    render(<PointsChart chart={runningTotals()} />);
    const days = within(screen.getByRole('group', { name: 'Pick a day' })).getAllByRole('button');
    expect(days.map((day) => day.textContent)).toEqual(['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']);
    // The two Sundays are told apart for a screen reader, and each name starts with the visible
    // text so voice control still works.
    const names = days.map((day) => day.getAttribute('aria-label'));
    expect(names[0]).toBe('Sun, Nov 1, start');
    expect(names[7]).toBe('Sun, Nov 8');
    expect(new Set(names).size).toBe(8);
    days.forEach((day) => expect(day.getAttribute('aria-label')?.startsWith(day.textContent ?? '?')).toBe(true));
  });

  it('names each team by text, not by color alone, and ends each line with its projected total', () => {
    const { container } = render(<PointsChart chart={runningTotals()} />);
    const legend = screen.getByRole('list');
    expect(within(legend).getByText('You')).toBeInTheDocument();
    expect(within(legend).getByText('Rivals')).toBeInTheDocument();
    expect(Array.from(container.querySelectorAll('.chart-end-label')).map((label) => label.textContent)).toEqual(['224', '211']);
  });

  it('starts on where the week stands, and a tap on a day shows both teams on it', async () => {
    render(<PointsChart chart={runningTotals()} />);
    const readout = () => screen.getByRole('list').closest('.chart-readout') as HTMLElement;
    expect(readout()).toHaveTextContent('Wednesday · banked');
    expect(readout()).toHaveTextContent('You150');
    expect(readout()).toHaveTextContent('Rivals133');

    await userEvent.click(screen.getByRole('button', { name: /^Fri/ }));
    expect(readout()).toHaveTextContent('Friday · projected');
    expect(readout()).toHaveTextContent('You224');
    expect(readout()).toHaveTextContent('Rivals211');
    expect(screen.getByRole('button', { name: /^Fri/ })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: /^Wed/ })).toHaveAttribute('aria-pressed', 'false');

    await userEvent.click(screen.getByRole('button', { name: /^Mon/ }));
    expect(readout()).toHaveTextContent('Monday · banked');
    expect(readout()).toHaveTextContent('You44');
  });

  it('moves between days with the arrow keys', async () => {
    render(<PointsChart chart={runningTotals()} />);
    await userEvent.click(screen.getByRole('button', { name: /^Wed/ }));
    await userEvent.keyboard('{ArrowRight}');
    expect(screen.getByRole('button', { name: /^Thu/ })).toHaveFocus();
    expect(screen.getByRole('button', { name: /^Thu/ })).toHaveAttribute('aria-pressed', 'true');
    await userEvent.keyboard('{ArrowLeft}{ArrowLeft}');
    expect(screen.getByRole('button', { name: /^Tue/ })).toHaveFocus();
  });

  it('on a Monday morning, with nothing banked, shows where the week is heading', () => {
    const chart = runningTotals();
    const bare = {
      ...chart,
      teams: chart.teams.map((team) => ({
        ...team,
        points: team.points.map((point, i) => ({
          day: point.day,
          actual: i === 0 ? 0 : null,
          projected: i === 0 ? 0 : (point.projected ?? 0) + i * 10,
        })),
      })),
    };
    const { container } = render(<PointsChart chart={bare} />);
    expect(screen.getByRole('list').closest('.chart-readout')).toHaveTextContent('Sunday · projected');
    // Only dotted lines: a solid one needs two banked days.
    expect(container.querySelectorAll('.chart-line:not(.chart-line-dotted)[d=""]')).toHaveLength(2);
  });

  it('gives the same numbers as a table, banked or projected, for anyone who cannot see the chart', async () => {
    render(<PointsChart chart={runningTotals()} />);
    await userEvent.click(screen.getByText('Show the numbers'));
    const table = screen.getByRole('table');
    const rows = within(table).getAllByRole('row').map((row) => row.textContent);
    expect(rows[0]).toBe('DayYouRivals');
    expect(rows[1]).toBe('Sun, Nov 1 (start)00');
    expect(rows[4]).toBe('Wed, Nov 4150133');
    expect(rows[5]).toBe('Thu, Nov 5187 projected172 projected');
    expect(rows[8]).toBe('Sun, Nov 8224 projected211 projected');
  });

  it('says what solid and dotted mean', () => {
    render(<PointsChart chart={runningTotals()} />);
    expect(screen.getByText(/Solid is points banked so far\. Dotted is the projection/)).toBeInTheDocument();
  });

  it('draws nothing for a chart it cannot read, and does not crash', () => {
    const { container } = render(<PointsChart chart={{ measure: 'points', teams: [] }} />);
    expect(container).toBeEmptyDOMElement();
  });
});
