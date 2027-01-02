import { Loader2 } from 'lucide-react';
import { Trouble } from '@/components/Trouble';
import { useKeysGoOn } from '@/hooks/useCardFocus';
import { type Lands, usePutLandMap } from '@/hooks/useLandMaps';
import type { OpenParcel } from '@/hooks/useParcels';
import { PLAIN } from '@/lib/landButtons';
import { landLayer, parcelLand } from '@/lib/landMaps';
import { useMayEdit } from '@/lib/mayEdit';

/** Why this parcel has no maps of its own, as far as its size says; null when it may have them. */
export const noMapsOf = ({ parcel, too_small }: OpenParcel): string | null =>
  too_small && parcel.properties.area_m2 !== null && parcel.properties.area_m2 < too_small.under_m2 ? too_small.says : null;

function SeeItsMaps({ busy, onPress }: { busy: boolean; onPress: () => void }) {
  // the key on the map speaks of the parcel then: to its name there, or to the key where it is folded
  const keysGoOn = useKeysGoOn(() =>
    document.querySelector<HTMLElement>('[aria-label="Legend"] [aria-haspopup="menu"], [aria-label^="Legend:"]'),
  );
  return (
    <button
      type="button"
      className={`${PLAIN} inline-flex items-center self-start`}
      aria-disabled={busy} // not disabled: that would take the keyboard's place away at once
      onClick={(e) => {
        keysGoOn(e);
        if (!busy) onPress();
      }}
    >
      {busy && <Loader2 className="mr-1.5 size-4 animate-spin" aria-hidden="true" />}
      {busy ? 'Reading the satellite…' : 'See its plants, water and soil'}
    </button>
  );
}

/** The way from a registered parcel to its own five maps: its plants come first, and the key on the map then speaks of it. Nothing where
 * that is so already. */
export function ParcelMaps({ open, ...lands }: Lands & { open: OpenParcel }) {
  const [code, { map, land }] = [parcelLand(open.parcel.properties.upi), lands];
  const mayEdit = useMayEdit();
  const put = usePutLandMap(lands, code);
  if (land.focus === code && land.shown(code)) return null;
  const there = map.layers.some((layer) => landLayer(layer)?.photo === code);
  if (!there && !mayEdit) return null;
  const none = noMapsOf(open);
  if (!there && none) return <p className="m-0 text-[12px] leading-snug text-fg-muted">{none}</p>;
  return (
    <div className="flex flex-col gap-1.5">
      <SeeItsMaps busy={put.busy !== null} onPress={() => (there ? land.go(code) : put.put('plants'))} />
      {put.problem && <Trouble>{put.problem}</Trouble>}
    </div>
  );
}
