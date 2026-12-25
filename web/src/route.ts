import { useCallback, useEffect, useState } from 'react';

export type Tab = 'today' | 'week';
/** What the app is showing: one of today's two tabs, or the new look being tried out beside them. */
export type View = Tab | 'new';

export const TAB_PATHS: Record<Tab, string> = { today: '/today', week: '/week' };
export const VIEW_PATHS: Record<View, string> = { ...TAB_PATHS, new: '/new' };

/** Anything that isn't /week or /new is Today, so "/" and unknown paths open the first tab. */
export function viewFromPath(path: string): View {
  const plain = path.replace(/\/+$/, '');
  return plain === VIEW_PATHS.week ? 'week' : plain === VIEW_PATHS.new ? 'new' : 'today';
}

/** The view shown, kept in the address (so a notification can open /today) and the back button. */
export function useView(): [View, (view: View) => void] {
  const [view, setView] = useState<View>(() => viewFromPath(window.location.pathname));

  useEffect(() => {
    const wanted = VIEW_PATHS[viewFromPath(window.location.pathname)];
    if (window.location.pathname !== wanted) window.history.replaceState(null, '', wanted);
    const onPop = () => setView(viewFromPath(window.location.pathname));
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  const go = useCallback((next: View) => {
    if (window.location.pathname !== VIEW_PATHS[next]) {
      window.history.pushState(null, '', VIEW_PATHS[next]);
    }
    setView(next);
  }, []);

  return [view, go];
}
