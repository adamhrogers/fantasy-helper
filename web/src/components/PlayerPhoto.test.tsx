import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Card, League } from '../api/types';
import { LEAGUE_A, LEAGUE_B, ME, NOW, card, report, reports } from '../test-fixtures';
import { PlayerPhoto } from './PlayerPhoto';
import { ReportsView } from './ReportsView';

const player = { name: 'Nikola Jokic' };

describe('PlayerPhoto', () => {
  it('shows the initials until the photo has loaded, then only the photo', () => {
    const { container } = render(<PlayerPhoto player={player} espnId="1966" />);
    const img = container.querySelector('img');
    expect(img?.src).toContain('/1966.png');
    expect(container).toHaveTextContent('NJ');
    fireEvent.load(img as HTMLImageElement);
    expect(container).toHaveTextContent('');
  });

  it('falls back to the initials when the photo fails, and tries again for another player', () => {
    const { container, rerender } = render(<PlayerPhoto player={player} espnId="1966" />);
    fireEvent.error(container.querySelector('img') as HTMLImageElement);
    expect(container.querySelector('img')).toBeNull();
    expect(container).toHaveTextContent('NJ');
    rerender(<PlayerPhoto player={{ name: 'Trey Murphy III' }} espnId="1967" />);
    expect(container.querySelector('img')).not.toBeNull();
  });

  it('asks for no picture when ESPN has no number for the player', () => {
    const { container } = render(<PlayerPhoto player={player} espnId={undefined} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container).toHaveTextContent('NJ');
  });
});

describe('photos in a report', () => {
  const move = card({ kind: 'move', data: { add: 'a', add_name: 'In Player', drop: 'b', drop_name: 'Out Player' } });
  const day = (cards: Card[]) => reports('2026-11-16', [report(LEAGUE_A, { cards })]);

  it('puts both players of a move beside its title, the add marked up and the drop marked down', () => {
    const { container } = render(<ReportsView reports={{ ...day([move]), espn_ids: { a: '1' } }} me={ME} now={NOW} />);
    const photos = Array.from(container.querySelectorAll('.photo'));
    expect(photos.map((photo) => photo.textContent)).toEqual(['IP', 'OP']);
    expect(photos.map((photo) => photo.querySelector('img') !== null)).toEqual([true, false]);
    expect(photos[0]?.querySelector('.photo-add')).not.toBeNull();
    expect(photos[1]?.querySelector('.photo-drop')).not.toBeNull();
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Add a player, drop another');
  });

  it('shows initials when an older API sends no numbers at all', () => {
    const older = day([move]);
    delete older.espn_ids;
    const { container } = render(<ReportsView reports={older} me={ME} now={NOW} />);
    expect(container.querySelectorAll('.photo')).toHaveLength(2);
    expect(container.querySelector('img')).toBeNull();
  });
});

describe('the league type under its name', () => {
  const typed = (league: League) => {
    render(<ReportsView reports={reports('2026-11-16', [report(league)])} me={{ ...ME, leagues: [league] }} now={NOW} />);
    return screen.getByRole('region', { name: league.name }).querySelector('.muted')?.textContent;
  };

  it.each([
    [LEAGUE_A, /^ESPN Points · Built/],
    [{ ...LEAGUE_A, format: 'categories' } as League, /^ESPN Categories · Built/],
    [LEAGUE_B, /^Sleeper Lock-In · Built/],
    [{ ...LEAGUE_B, format: null } as League, /^Sleeper · Built/],
    [{ ...LEAGUE_B, format: 'brand_new' } as unknown as League, /^Sleeper · Built/],
  ])('case %#', (league, expected) => expect(typed(league)).toMatch(expected));
});
