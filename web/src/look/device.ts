import { useCallback, useLayoutEffect, useState } from 'react';

// What this phone remembers about the new look: the colors and the league last opened. Kept on the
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

export type Theme = 'dark' | 'light';

const THEME_KEY = 'fh-look-theme';
export const LEAGUE_KEY = 'fh-look-league';

/** The color behind the phone's own status bar: the header's (`--card` in look.css). */
const BAR: Record<Theme, string> = { dark: '#17191d', light: '#ffffff' };

/** Dark, or light once the person has switched to it. Set on the page itself while the new look is
 *  open (look.css reads it there), and taken off again when it closes. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => (remembered(THEME_KEY) === 'light' ? 'light' : 'dark'));

  useLayoutEffect(() => {
    const page = document.documentElement;
    const bars = [...document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')];
    const before = bars.map((bar) => bar.content);
    page.dataset.look = theme;
    bars.forEach((bar) => (bar.content = BAR[theme]));
    return () => {
      delete page.dataset.look;
      bars.forEach((bar, i) => (bar.content = before[i] ?? ''));
    };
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
