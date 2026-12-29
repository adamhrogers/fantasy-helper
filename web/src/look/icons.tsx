// The app's icons, drawn as strokes on a 24 by 24 grid.
export const ICONS = {
  up: 'M12 19V5M5 12l7-7 7 7',
  down: 'M12 5v14M5 12l7 7 7-7',
  above: 'M6 15l6-6 6 6',
  below: 'M6 9l6 6 6-6',
  normal: 'M6 10h12M6 15h12',
  chevron: 'M6 9l6 6 6-6',
  close: 'M6 6l12 12M18 6L6 18',
  check: 'M5 12l5 5 9-10',
  warning: 'M12 4l9 16H3zM12 10v4M12 17h.01',
  star: 'M12 4l2.5 5.2 5.5.8-4 4 1 5.6-5-2.7-5 2.7 1-5.6-4-4 5.5-.8z',
  moon: 'M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5z',
  sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.4 1.4M17.6 17.6L19 19M5 19l1.4-1.4M17.6 6.4L19 5',
  jersey: 'M8 3v3a4 4 0 0 0 8 0V3h3v5c-1 1-1 3 0 4v9H5v-9c1-1 1-3 0-4V3z',
  claude: 'M5 5h14v11h-8l-4 4v-4H5z',
  engine: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  lock: 'M6 11h12v9H6zM8.5 11V7.5a3.5 3.5 0 0 1 7 0V11',
  games: 'M4 6h16v14H4zM4 10h16M8 3v4M16 3v4',
  cards: 'M5 6h14v12H5zM5 10h14',
  refresh: 'M20 11a8 8 0 1 0-2.3 6.3M20 5v6h-6',
  take: 'M5 20l1-4L16.5 5.5l3 3L9 19zM14 8l3 3',
  out: 'M14 5h5v14h-5M4 12h10M10 8l4 4-4 4',
} as const;

export type IconName = keyof typeof ICONS;

/** An icon is a picture of words that are beside it, or on the control it sits in, so screen
 *  readers skip it. */
export function Icon({ name, size = 18, weight = 2.4 }: { name: IconName; size?: number; weight?: number }) {
  return (
    <svg className="lk-icon" width={size} height={size} viewBox="0 0 24 24" strokeWidth={weight} aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

/** Wait. A filled shape, unlike the rest: an hourglass drawn in thin lines doesn't read at 20 px. */
export function Hourglass({ size = 18 }: { size?: number }) {
  return (
    <svg className="lk-hourglass" width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
      <path d="M5 2h14v3h-1.3c0 3.7-2.3 5.4-4 7 1.7 1.6 4 3.3 4 7H19v3H5v-3h1.3c0-3.7 2.3-5.4 4-7-1.7-1.6-4-3.3-4-7H5zM8.4 5c.05.9.25 1.7.6 2.4h6c.35-.7.55-1.5.6-2.4zM12 13.6c-1.5 1.3-3 2.5-3.45 4.3L12 15.9l3.45 2c-.45-1.8-1.95-3-3.45-4.3z" />
    </svg>
  );
}
