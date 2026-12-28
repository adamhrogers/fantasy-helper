import { useEffect, useState } from 'react';
import { initialsOf, photoUrl, type CardPlayer } from '../lib/players';

/** Tries after a photo fails, and how long to wait before each: a dropped connection is common on a phone. */
export const RETRY_AFTER_MS = [1_000, 5_000];

/** One player's photo in a circle, or their initials when ESPN has none, it can't be had, or it isn't
 *  ready to draw yet. There is always one of the two: a circle is never empty.
 *
 *  "Loaded" isn't "ready": the browser still has to decode the picture, and Safari can report a
 *  photo loaded and draw nothing. So the initials go only once it has decoded, and `decoding="sync"`
 *  has the picture drawn together with everything around it, also when it scrolls back into view. */
export function PhotoFace({ name, espnId }: { name: string; espnId: string | undefined }) {
  const url = photoUrl(espnId);
  // Keyed by the address: a new player in the same place starts afresh.
  return (
    <span className="photo-face">
      {url === null ? initialsOf(name) : <Picture key={url} url={url} name={name} />}
    </span>
  );
}

function Picture({ url, name }: { url: string; name: string }) {
  const [state, setState] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [tries, setTries] = useState(0);
  useEffect(() => {
    const wait = RETRY_AFTER_MS[tries];
    if (state !== 'failed' || wait === undefined) return;
    const timer = setTimeout(() => {
      setTries(tries + 1);
      setState('loading');
    }, wait);
    return () => clearTimeout(timer);
  }, [state, tries]);

  const decode = async (img: HTMLImageElement) => {
    try {
      await img.decode();
      setState(img.naturalWidth > 0 ? 'ready' : 'failed');
    } catch {
      setState('failed');
    }
  };
  return (
    <>
      {state !== 'ready' && initialsOf(name)}
      {state !== 'failed' && (
        <img
          key={tries}
          src={url}
          alt=""
          width={44}
          height={32}
          decoding="sync"
          className={state === 'ready' ? undefined : 'photo-waiting'}
          onLoad={(event) => void decode(event.currentTarget)}
          onError={() => setState('failed')}
        />
      )}
    </>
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
