import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { LEAGUE_A, card, report } from '../test-fixtures';
import { PlayerPhoto } from './PlayerPhoto';
import { ReportCards } from './ReportCards';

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
  const view = (espnIds: Record<string, string>) => render(<ReportCards report={report(LEAGUE_A)} cards={[move]} espnIds={espnIds} />);

  it('puts both players of a move beside its title, the add marked up and the drop marked down', () => {
    const { container } = view({ a: '1' });
    const photos = Array.from(container.querySelectorAll('.photo'));
    expect(photos.map((photo) => photo.textContent)).toEqual(['IP', 'OP']);
    expect(photos.map((photo) => photo.querySelector('img') !== null)).toEqual([true, false]);
    expect(photos[0]?.querySelector('.photo-add')).not.toBeNull();
    expect(photos[1]?.querySelector('.photo-drop')).not.toBeNull();
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Add a player, drop another');
  });

  it('shows initials when there are no numbers at all', () => {
    const { container } = view({});
    expect(container.querySelectorAll('.photo')).toHaveLength(2);
    expect(container.querySelector('img')).toBeNull();
  });
});
