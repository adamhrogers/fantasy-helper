import { useState } from 'react';
import { initialsOf, photoUrl, type CardPlayer } from '../lib/players';

/** One player's photo in a circle, or their initials when ESPN has none, it fails to load, or it is
 *  still loading (the initials sit behind it). */
export function PhotoFace({ name, espnId }: { name: string; espnId: string | undefined }) {
  const url = photoUrl(espnId);
  // The address that failed, not just "failed": a new player in the same place gets a fresh try.
  const [failed, setFailed] = useState<string | null>(null);
  const [loaded, setLoaded] = useState<string | null>(null);
  return (
    <span className="photo-face">
      {(url === null || loaded !== url) && initialsOf(name)}
      {url && failed !== url && (
        <img
          src={url}
          alt=""
          width={44}
          height={32}
          decoding="async"
          onLoad={() => setLoaded(url)}
          onError={() => setFailed(url)}
        />
      )}
    </span>
  );
}

/** A photo as the cards show it. A move's carries an arrow: green and up for an add, red and down
 *  for a drop. It is a picture of what the text beside it already says, so screen readers skip it. */
export function PlayerPhoto({ player, espnId }: { player: Pick<CardPlayer, 'name' | 'move'>; espnId: string | undefined }) {
  return (
    <span className="photo" aria-hidden="true">
      <PhotoFace name={player.name} espnId={espnId} />
      {player.move && (
        <span className={`photo-mark photo-${player.move}`}>
          <svg viewBox="0 0 12 12" width="10" height="10">
            <path d={player.move === 'add' ? 'M6 10V2M2.5 5.5 6 2l3.5 3.5' : 'M6 2v8M2.5 6.5 6 10l3.5-3.5'} />
          </svg>
        </span>
      )}
    </span>
  );
}
