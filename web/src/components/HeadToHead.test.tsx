import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Card } from '../api/types';
import { LEAGUE_B, ME, NOW, card, ok, report, reports } from '../test-fixtures';
import { headToHeadRowsOf } from './HeadToHead';
import { ReportsView } from './ReportsView';

const side = (name: string, status = 'Locked Tue at 51.0') => ({ name, slot: 'PG', average: 'avg 44.1', status });
const h2hCard = (rows: unknown, extra: Partial<Card> = {}) =>
  card({
    id: 'head-to-head',
    kind: 'head_to_head',
    title: 'You vs Them Squad: starters side by side',
    items: ['1. You: Mia (PG), avg 44.1. Locked Tue at 51.0', '1. Them Squad: Tom (PG), avg 44.1. Locked Tue at 51.0'],
    data: { opponent: 'Them Squad', rows } as unknown as Card['data'],
    ...extra,
  });

function view(c: Card, lockActions?: Parameters<typeof ReportsView>[0]['lockActions']) {
  return render(
    <ReportsView reports={reports('2026-11-16', [report(LEAGUE_B, { cards: [c] })])} me={ME} now={NOW} lockActions={lockActions} />,
  );
}

describe('the head-to-head card', () => {
  it('shows both columns under headings that name the teams', () => {
    view(h2hCard([{ rank: 1, mine: side('Mia'), theirs: side('Tom', 'Not tapped (Mon 29.5), 2 games left, est. 47.0 ± 9.0') }]));
    expect(screen.getByRole('columnheader', { name: 'You' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Them Squad' })).toBeInTheDocument();
    const row = screen.getByRole('row', { name: /Mia/ });
    const cells = within(row).getAllByRole('cell');
    expect(cells).toHaveLength(2);
    expect(cells[0]).toHaveTextContent('Mia');
    expect(cells[0]).toHaveTextContent('Locked Tue at 51.0');
    expect(cells[1]).toHaveTextContent('Tom');
    expect(cells[1]).toHaveTextContent('Not tapped (Mon 29.5), 2 games left, est. 47.0 ± 9.0');
    expect(within(row).getByRole('rowheader')).toHaveTextContent('1');
  });

  it('says so in words when a side has no counterpart', () => {
    view(h2hCard([{ rank: 1, mine: side('Mia'), theirs: side('Tom') }, { rank: 2, mine: side('Max'), theirs: null }]));
    const row = screen.getByRole('row', { name: /Max/ });
    expect(within(row).getAllByRole('cell')[1]).toHaveTextContent('No counterpart');
  });

  it('does not show the rows twice: the bullets give way to the table', () => {
    const { container } = view(h2hCard([{ rank: 1, mine: side('Mia'), theirs: side('Tom') }]));
    expect(container.querySelector('.card-items')).toBeNull();
    expect(screen.getAllByText('Mia')).toHaveLength(1);
    expect(screen.queryByText(/1\. You: Mia/)).toBeNull();
  });

  it.each([
    ['rows missing', undefined],
    ['rows not a list', 'nope'],
    ['no rows', []],
    ['a row that is not an object', [3]],
    ['a row without a status', [{ rank: 1, mine: { name: 'Mia' }, theirs: null }]],
    ['a row with neither side', [{ rank: 1, mine: null, theirs: null }]],
    ['a row without a rank', [{ mine: side('Mia'), theirs: null }]],
  ])('falls back to the bullets for %s', (_name, rows) => {
    const { container } = view(h2hCard(rows));
    expect(container.querySelector('table')).toBeNull();
    expect(screen.getByText('1. You: Mia (PG), avg 44.1. Locked Tue at 51.0')).toBeInTheDocument();
  });

  it('shows without lock actions (an old report, the weekly overview) and with them', () => {
    const rows = [{ rank: 1, mine: side('Mia'), theirs: side('Tom') }];
    const { unmount } = view(h2hCard(rows), undefined);
    expect(screen.getByRole('columnheader', { name: 'You' })).toBeInTheDocument();
    unmount();
    view(h2hCard(rows), {
      locks: { locks: [] },
      lock: vi.fn(async () => ok(null)),
      unlock: vi.fn(async () => ok(null)),
    } as never);
    expect(screen.getByRole('columnheader', { name: 'You' })).toBeInTheDocument();
  });

  it('names the opponent "Opponent" when the card does not carry the name', () => {
    view(h2hCard([{ rank: 1, mine: side('Mia'), theirs: side('Tom') }], { data: { rows: [{ rank: 1, mine: side('Mia'), theirs: side('Tom') }] } as unknown as Card['data'] }));
    expect(screen.getByRole('columnheader', { name: 'Opponent' })).toBeInTheDocument();
  });

  it('only reads its own kind', () => {
    expect(headToHeadRowsOf(card({ kind: 'recap', data: { rows: [{ rank: 1, mine: side('A'), theirs: null }] } as unknown as Card['data'] }))).toBeNull();
  });

  it('shows a long name whole inside the table (the wrapping itself is CSS, not tested here)', () => {
    view(h2hCard([{ rank: 1, mine: side('A'.repeat(80)), theirs: side('B'.repeat(80)) }]));
    expect(screen.getByRole('table')).toHaveClass('h2h');
    expect(screen.getByText('A'.repeat(80))).toBeInTheDocument();
    expect(screen.getByText('B'.repeat(80))).toBeInTheDocument();
  });
});
