import { beforeEach, describe, expect, it, vi } from 'vitest';
import { LEAGUE_A, ME, NOW, report, reports } from '../test-fixtures';
import { forget, readSaved, save } from './saved';

const SAVED = { me: ME, daily: reports('2026-11-16', [report(LEAGUE_A)]), locks: { locks: [] }, at: NOW };

beforeEach(() => window.localStorage.clear());

describe('the copy of the last open', () => {
  it('comes back as it was saved, until it is forgotten', () => {
    expect(readSaved()).toBeNull();
    save(SAVED);
    expect(readSaved()).toEqual(SAVED);
    forget();
    expect(readSaved()).toBeNull();
    expect(window.localStorage).toHaveLength(0);
  });

  it('is ignored when another version of the app wrote it, or it can’t be read', () => {
    save(SAVED);
    const [key] = Object.keys(window.localStorage);
    const written = JSON.parse(window.localStorage.getItem(key!)!) as object;
    window.localStorage.setItem(key!, JSON.stringify({ ...written, build: 'another' }));
    expect(readSaved()).toBeNull();
    for (const broken of ['{', 'null', '[]', JSON.stringify({ ...written, at: 'never' }), JSON.stringify({ ...written, daily: null })]) {
      window.localStorage.setItem(key!, broken);
      expect(readSaved()).toBeNull();
    }
  });

  it('leaves no older copy behind when the phone has no room for the new one', () => {
    save(SAVED);
    const full = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    save(SAVED);
    full.mockRestore();
    expect(readSaved()).toBeNull();
  });
});
