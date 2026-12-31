import { useEffect, useRef, type RefObject } from 'react';

/** What a sheet over the page needs: it takes the focus as it opens, Escape closes it, and the page
 *  behind doesn't scroll. (Home makes that page `inert`, so focus and screen readers stay in it.) */
export function useSheet(onClose: () => void): RefObject<HTMLDivElement | null> {
  const sheet = useRef<HTMLDivElement>(null);
  useEffect(() => {
    sheet.current?.focus();
    const page = document.body.style;
    const before = page.overflow;
    page.overflow = 'hidden';
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => {
      page.overflow = before;
      document.removeEventListener('keydown', onKey);
    };
  }, [onClose]);
  return sheet;
}
