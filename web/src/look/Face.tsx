import { PhotoFace } from '../components/PlayerPhoto';
import type { EspnIds } from '../lib/players';
import { Icon, type IconName } from './icons';

/** What the small badge on a photo says, and its color. */
export type Badge = 'add' | 'drop' | 'above' | 'normal' | 'below' | 'star' | 'out' | 'lock';

const BADGE_ICONS: Record<Badge, IconName> = {
  add: 'up',
  drop: 'down',
  above: 'above',
  normal: 'normal',
  below: 'below',
  star: 'star',
  out: 'close',
  lock: 'lock',
};

interface FaceProps {
  player: { player_id: string; name: string };
  espnIds: EspnIds;
  size?: 'xs' | 'sm' | 'md' | 'lg';
  badge?: Badge | null;
  dim?: boolean;
}

/** A player's photo with a badge on its corner. The words beside it, or on the button around it,
 *  say the same, so screen readers skip it. */
export function Face({ player, espnIds, size = 'md', badge, dim }: FaceProps) {
  return (
    <span className={`lk-face lk-face-${size}${dim ? ' lk-face-dim' : ''}`} aria-hidden="true">
      <PhotoFace name={player.name} espnId={espnIds[player.player_id]} />
      {badge && (
        <span className={`lk-badge lk-badge-${badge}`}>
          <Icon name={BADGE_ICONS[badge]} size={14} weight={3.2} />
        </span>
      )}
    </span>
  );
}
