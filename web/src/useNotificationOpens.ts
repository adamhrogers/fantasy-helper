import { useEffect } from 'react';

/** Tapping a notification while the app is open: the service worker focuses the window and posts
 *  {type: 'OPEN'}; the app has one screen, so all that is left to do is load the latest report. */
export function useNotificationOpens(onOpen: () => void): void {
  useEffect(() => {
    const container = typeof navigator === 'undefined' ? undefined : navigator.serviceWorker;
    if (!container) return; // (not every browser, and not the test environment, has one)
    const listener = (event: MessageEvent) => {
      const data = event.data as { type?: unknown } | null;
      if (data?.type === 'OPEN') onOpen();
    };
    container.addEventListener('message', listener);
    return () => container.removeEventListener('message', listener);
  }, [onOpen]);
}
