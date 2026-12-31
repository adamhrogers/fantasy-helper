const LEVELS: Record<string, number> = { low: 1, medium: 2, high: 3 };

/** One, two or three bars for "low", "medium" or "high". The word itself is always written nearby. */
export function Confidence({ word }: { word: string }) {
  const level = LEVELS[word] ?? 0;
  return (
    <span className="lk-bars" aria-hidden="true">
      {[1, 2, 3].map((bar) => (
        <span key={bar} className={bar <= level ? 'lk-bar-on' : ''} />
      ))}
    </span>
  );
}
