import { useCallback, useLayoutEffect, useState } from 'react';

// What this phone remembers about the app: the colors and the league last opened. Kept on the
// phone only. Storage can be switched off or full, and then the app just starts from the defaults.

export function remembered(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function remember(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Nothing to do: it is asked for again next time.
  }
}

export function forgetItem(key: string): void {
  try {
    window.localStorage.removeItem(key);
  } catch {
    // Storage is switched off, so nothing was kept.
  }
}

export type Theme = 'dark' | 'light';

const THEME_KEY = 'fh-look-theme';
export const LEAGUE_KEY = 'fh-look-league';

/** The color behind the phone's own status bar: the header's (`--card` in styles.css). */
const BAR: Record<Theme, string> = { dark: '#17191d', light: '#ffffff' };

/** Dark, or light once the person has switched to it. Set on the page itself, where styles.css
 *  reads it, so the sign-in screen has the same colors. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => (remembered(THEME_KEY) === 'light' ? 'light' : 'dark'));

  useLayoutEffect(() => {
    document.documentElement.dataset.look = theme;
    const bar = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
    if (bar) bar.content = BAR[theme];
  }, [theme]);

  const flip = useCallback(() => {
    setTheme((now) => {
      const next = now === 'dark' ? 'light' : 'dark';
      remember(THEME_KEY, next);
      return next;
    });
  }, []);
  return [theme, flip];
}
