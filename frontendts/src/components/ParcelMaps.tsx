import { Loader2 } from 'lucide-react';
import { Trouble } from '@/components/Trouble';
import { type Lands, usePutLandMap } from '@/hooks/useLandMaps';
import type { OpenParcel } from '@/hooks/useParcels';
import { PLAIN } from '@/lib/landButtons';
import { landLayer, parcelLand, reasonAlone } from '@/lib/landMaps';
import { useMayEdit } from '@/lib/mayEdit';

/** One square of the satellite: a smaller parcel has no figure (place_land.place says so too, and what else can be in the way). */
const TOO_SMALL_M2 = 100;

/** Why this parcel has no maps of its own, as far as its size says; null when it may have them. */
export const noMapsOf = ({ parcel }: OpenParcel): string | null =>
  parcel.properties.area_m2 !== null && parcel.properties.area_m2 < TOO_SMALL_M2
    ? 'Too small for the satellite, which sees squares of 10 by 10 m.'
    : null;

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
      <button
        type="button"
        className={`${PLAIN} inline-flex items-center self-start`}
        disabled={put.isPending}
        onClick={() => (there ? land.go(code) : put.mutate({ place: code, key: 'plants' }))}
      >
        {put.isPending && <Loader2 className="mr-1.5 size-4 animate-spin" aria-hidden="true" />}
        {put.isPending ? 'Reading the satellite…' : 'See its plants, water and soil'}
      </button>
      {put.isError && <Trouble>{reasonAlone(put.error.message)}</Trouble>}
    </div>
  );
}
