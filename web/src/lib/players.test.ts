import { describe, expect, it } from 'vitest';
import type { Card } from '../api/types';
import { card } from '../test-fixtures';
import { initialsOf, photoUrl, playersOf } from './players';

describe('photoUrl', () => {
  it('is ESPN’s headshot for a player ESPN has a number for', () => {
    expect(photoUrl('1966')).toBe(
      'https://a.espncdn.com/combiner/i?img=/i/headshots/nba/players/full/1966.png&w=176&h=128',
    );
  });

  it.each([undefined, '', 'abc', '12/../x', '1&w=9', '-5'])('is nothing for %s, which is not a number', (id) => {
    expect(photoUrl(id)).toBeNull();
  });
});

describe('initialsOf', () => {
  it.each([
    ['Nikola Jokic', 'NJ'],
    ['Jaren Jackson Jr.', 'JJ'],
    ['Trey Murphy III', 'TM'],
    ['Karl-Anthony Towns', 'KT'],
    ['Nene', 'N'],
    ['Élie Okobo', 'ÉO'],
    ['  ', '?'],
  ])('%s is %s', (name, initials) => expect(initialsOf(name)).toBe(initials));
});

describe('playersOf', () => {
  it('reads the add and the drop of a move, in that order', () => {
    const move = card({ kind: 'move', data: { drop: 'b', drop_name: 'Out Player', add: 'a', add_name: 'In Player' } });
    expect(playersOf(move)).toEqual([
      { id: 'a', name: 'In Player', move: 'add' },
      { id: 'b', name: 'Out Player', move: 'drop' },
    ]);
  });

  it('reads the one player of a lock call', () => {
    const lock = card({ kind: 'lock_or_pass', data: { player_id: 'a', player: 'One Player' } });
    expect(playersOf(lock)).toEqual([{ id: 'a', name: 'One Player' }]);
  });

  it.each([
    ['no data', { kind: 'move' }],
    ['a player with no name', { kind: 'lock_or_pass', data: { player_id: 'a' } }],
    ['ids that are not text', { kind: 'move', data: { add: 4, add_name: 'X', drop: null } }],
    ['another kind of card', { kind: 'recap', data: { player_id: 'a', player: 'X' } }],
  ] as [string, Partial<Card>][])('finds nobody on a card with %s', (_why, overrides) => {
    expect(playersOf(card(overrides))).toEqual([]);
  });
});
