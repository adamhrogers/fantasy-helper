import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { LeagueScreen, Swing } from '../api/types';
import { endScale } from '../lib/screen';
import { pointsScreen } from '../test-fixtures';
import { HowItCouldEnd } from './HowItCouldEnd';
import { ListedContext } from './Listed';

const mine: Swing = { player_id: 'a', name: 'A Star', mine: true, chance: 0.45, games: 2, gain: 58.4, counted: 24.9, win_if_plays: 0.71, win_if_sits: 0.55 };
const theirs: Swing = { player_id: 'b', name: 'B Star', mine: false, chance: 0.6, games: 1, gain: 30, counted: 18, win_if_plays: 0.6, win_if_sits: 0.7 };

const show = (overrides: Partial<LeagueScreen> = {}) =>
  render(
    <ListedContext value={{ a: 'out' }}>
      <HowItCouldEnd screen={pointsScreen(overrides)} opponent="Rivals" espnIds={{}} />
    </ListedContext>,
  );

describe('how it could end', () => {
  it('gives both teams’ likely finals', () => {
    show();
    const card = screen.getByRole('region', { name: 'How it could end' });
    expect(within(card).getAllByRole('listitem').map((row) => row.textContent)).toEqual(['You 198 to 250', 'Rivals 185 to 237']);
    expect(within(card).queryByRole('button')).toBeNull(); // everyone is expected to play
  });

  it('opens the players who may not play: if he sits, as counted, and if he plays', async () => {
    show({ swings: [mine, theirs] });
    const button = screen.getByRole('button', { name: '2 players may not play' });
    expect(screen.queryByText('A Star')).toBeNull();
    await userEvent.setup().click(button);
    const star = screen.getByRole('listitem', { name: 'A Star (out)' });
    expect(star).toHaveTextContent('45% to play each of 2 games');
    expect(within(star).getAllByRole('definition').map((d) => d.textContent)).toEqual(['0 55% to win', '+24.9', '+58.4 71% to win']);
    expect(screen.getByRole('listitem', { name: 'B Star' })).toHaveTextContent('Rivals · 60% to play 1 game');
  });

  it('draws a player who costs points by playing', async () => {
    show({ swings: [{ ...mine, gain: -17, counted: -7.6 }] });
    await userEvent.setup().click(screen.getByRole('button', { name: '1 player may not play' }));
    const star = screen.getByRole('listitem', { name: 'A Star (out)' });
    expect(within(star).getAllByRole('definition').map((d) => d.textContent)).toEqual(['0 55% to win', '−7.6', '−17.0 71% to win']);
    expect(star.querySelector('.lk-swing-bar span')).toHaveStyle({ width: '100%' });
  });

  it('leaves out the chance to win when there is none', async () => {
    show({ swings: [{ ...mine, win_if_plays: null, win_if_sits: null }] });
    await userEvent.setup().click(screen.getByRole('button', { name: '1 player may not play' }));
    expect(screen.queryByText(/to win/)).toBeNull();
  });

  it.each([
    ['a week without a matchup', { matchup: null }],
    ['a report from before the ranges', { my_range: null, their_range: null }],
  ])('shows nothing for %s', (_, overrides) => {
    const { container } = show(overrides);
    expect(container).toBeEmptyDOMElement();
  });

  it('puts both teams on one scale', () => {
    const at = endScale([{ low: 100, high: 200 }, { low: 150, high: 300 }]); // prettier-ignore
    expect(at(100)).toBeCloseTo(4.55, 1);
    expect(at(300)).toBeCloseTo(95.45, 1);
    expect(at(1000)).toBe(100);
  });
});
