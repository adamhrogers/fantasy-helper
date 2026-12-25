import { percent } from '../lib/screen';

/** The chance to win the matchup, as logged by the morning run: blue for the user, red for the
 *  opponent. */
export function WinBar({ chance }: { chance: number }) {
  const text = percent(chance);
  return (
    <div className="lk-win" role="img" aria-label={`${text} chance to win`}>
      <span className="lk-win-bar">
        <span style={{ width: `${chance * 100}%` }} />
      </span>
      <b>{text}</b>
      <span className="lk-muted">to win</span>
    </div>
  );
}
