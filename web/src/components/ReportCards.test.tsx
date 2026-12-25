import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Card, League } from '../api/types';
import { LEAGUE_A, LEAGUE_B, card, report } from '../test-fixtures';
import { leagueType, ReportCards } from './ReportCards';

const view = (cards: Card[]) => render(<ReportCards report={report(LEAGUE_A, { cards })} cards={cards} espnIds={{}} />);

describe('a report’s cards', () => {
  it('keep the order the report gave them, even for kinds the app does not know', () => {
    view([card({ id: '1', title: 'First', kind: 'recap' }), card({ id: '2', title: 'Second', kind: 'zzz' as never }), card({ id: '3', title: 'Third', kind: 'move' })]);
    expect(screen.getAllByRole('heading', { level: 3 }).map((heading) => heading.textContent)).toEqual(['First', 'Second', 'Third']);
  });

  it('say so when there are none', () => {
    view([]);
    expect(screen.getByText('This report has no cards.')).toBeInTheDocument();
  });

  it('show an old side by side card as its plain lines', () => {
    view([card({ id: 'head-to-head', kind: 'head_to_head', items: ['1. You: A Player (PG), avg 40.0'] })]);
    expect(screen.getByRole('listitem')).toHaveTextContent('1. You: A Player (PG), avg 40.0');
  });
});

describe('the kind of league', () => {
  it.each([
    [LEAGUE_A, 'ESPN Points'],
    [{ ...LEAGUE_A, format: 'categories' } as League, 'ESPN Categories'],
    [LEAGUE_B, 'Sleeper Lock-In'],
    [{ ...LEAGUE_B, format: null } as League, 'Sleeper'],
    [{ ...LEAGUE_B, format: 'brand_new' } as unknown as League, 'Sleeper'],
  ])('case %#', (league, expected) => expect(leagueType(league)).toBe(expected));
});
