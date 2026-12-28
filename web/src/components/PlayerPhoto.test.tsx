import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { LEAGUE_A, card, report } from '../test-fixtures';
import { PlayerPhoto, RETRY_AFTER_MS } from './PlayerPhoto';
import { ReportCards } from './ReportCards';

const player = { name: 'Nikola Jokic' };

describe('PlayerPhoto', () => {
  const imageIn = (container: HTMLElement) => container.querySelector('img') as HTMLImageElement;

  it('keeps the initials until the photo can be drawn, not just until it has loaded', async () => {
    const { container } = render(<PlayerPhoto player={player} espnId="1966" />);
    const img = imageIn(container);
    expect(img.src).toContain('/1966.png');
    expect(container).toHaveTextContent('NJ');
    let decoded = () => {};
    img.decode = () => new Promise((resolve) => (decoded = resolve));
    Object.defineProperty(img, 'naturalWidth', { value: 176 });
    fireEvent.load(img);
    expect(container).toHaveTextContent('NJ');
    expect(img).toHaveClass('photo-waiting');
    await act(async () => decoded());
    expect(container.textContent).toBe('');
    expect(img).not.toHaveClass('photo-waiting');
  });

  it('shows the initials when the photo loads but can’t be drawn', async () => {
    const { container } = render(<PlayerPhoto player={player} espnId="1966" />);
    const img = imageIn(container);
    img.decode = () => Promise.reject(new Error('EncodingError'));
    await act(async () => fireEvent.load(img));
    expect(container).toHaveTextContent('NJ');
    expect(container.querySelector('img')).toBeNull();
  });

  it('tries a failed photo again, then settles on the initials', () => {
    vi.useFakeTimers();
    try {
      const { container } = render(<PlayerPhoto player={player} espnId="1966" />);
      for (const wait of RETRY_AFTER_MS) {
        fireEvent.error(imageIn(container));
        expect(container.querySelector('img')).toBeNull();
        expect(container).toHaveTextContent('NJ');
        act(() => vi.advanceTimersByTime(wait));
        expect(container.querySelector('img')).not.toBeNull();
      }
      fireEvent.error(imageIn(container));
      act(() => vi.advanceTimersByTime(60_000));
      expect(container.querySelector('img')).toBeNull();
      expect(container).toHaveTextContent('NJ');
    } finally {
      vi.useRealTimers();
    }
  });

  it('starts afresh for another player in the same place', () => {
    const { container, rerender } = render(<PlayerPhoto player={player} espnId="1966" />);
    fireEvent.error(imageIn(container));
    expect(container.querySelector('img')).toBeNull();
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
