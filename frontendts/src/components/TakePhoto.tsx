import { Camera, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { clockHere, type PhonePlace, type PhonePlaceNow, usePhonePlace } from '@/hooks/usePhonePlace';
import { farOff, SURE_M } from '@/lib/inspectionPhoto';

// Photos taken in Ingabe, on a phone. The phone's browser takes the place out of a photo made in a page, so the phone's
// own place goes with it, and the server settles where each photo stands (src/services/photo_inspections.py).

/** What the phone said of one photo's place (TakenHere in src/routes/postgres_routes.py). */
export type TakenHere = PhonePlace & { filename: string };

interface Taken {
  file: File;
  picture: string;
  places: PhonePlace[]; // the last before it was taken, then those that followed
}

/** Whether this is a phone or a tablet: elsewhere a page cannot open a camera, only the files. */
export const hasCamera = () => window.matchMedia?.('(pointer: coarse)').matches ?? false;

const within = (metres: number) => (metres <= SURE_M ? `${Math.round(metres)} m` : farOff(metres));

function placeSaid(now: PhonePlaceNow): string {
  if (now === 'finding') return 'Finding where you are…';
  if (now === 'refused') return "Ingabe may not see where you are. Allow location for this site in your phone's settings.";
  if (now === 'unknown') return 'Your phone does not know where it is.';
  return `Ingabe knows where you are, to within ${within(now.error_m)}.`;
}

// A phone says its place about once a second: past this many its owner has walked on. The server picks the surest.
const MOST_PLACES = 20;
const andNow = (places: PhonePlace[], now: PhonePlaceNow) =>
  typeof now === 'object' && now.at !== places.at(-1)?.at && places.length < MOST_PLACES ? [...places, now] : places;

export function TakePhoto({
  isOpen,
  onClose,
  onAdd,
}: {
  isOpen: boolean;
  onClose: () => void;
  onAdd: (photos: File[], takenHere: TakenHere[]) => void;
}) {
  const [taken, setTaken] = useState<Taken[]>([]);
  const { now, asking } = usePhonePlace(isOpen, taken.length);
  const camera = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setTaken((photos) => photos.map((photo) => ({ ...photo, places: andNow(photo.places, now) })));
  }, [now]);

  const close = () => {
    for (const { picture } of taken) URL.revokeObjectURL(picture);
    setTaken([]);
    onClose();
  };

  const keep = (photo: File) => {
    // every photo from a phone's camera is called "image.jpg"
    const clock = clockHere(Date.now()).slice(0, 19).replace('T', ' ').replace(/:/g, '.');
    const kind = /\.\w+$/.exec(photo.name)?.[0].toLowerCase() ?? '.jpg';
    const file = new File([photo], `Photo ${clock}${kind}`, { type: photo.type, lastModified: photo.lastModified });
    setTaken((photos) => [...photos, { file, picture: URL.createObjectURL(file), places: andNow([], now) }]);
  };

  const leaveOut = ({ file, picture }: Taken) => {
    URL.revokeObjectURL(picture);
    setTaken((photos) => photos.filter((photo) => photo.file !== file));
  };

  const add = () => {
    onAdd(
      taken.map(({ file }) => file),
      taken.flatMap(({ file, places }) => places.map((place) => ({ ...place, filename: file.name }))),
    );
    close();
  };

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && close()}>
      {/* a slip of the thumb beside the window must not throw photos away: a phone keeps no other copy of them */}
      <DialogContent
        className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-md"
        onInteractOutside={(e) => taken.length > 0 && e.preventDefault()}
      >
        <DialogHeader>
          <DialogTitle>Take a photo</DialogTitle>
          <DialogDescription>It goes on the map where you stand.</DialogDescription>
        </DialogHeader>
        <p role="status" className="m-0 text-center text-sm text-muted-foreground sm:text-left">
          {placeSaid(now)}
        </p>
        {taken.length > 0 && (
          <ul className="m-0 grid list-none grid-cols-3 gap-2 p-0">
            {taken.map((photo, i) => (
              <li key={photo.picture} className="relative">
                <img src={photo.picture} alt={`Photo ${i + 1}`} className="aspect-square w-full rounded-md object-cover" />
                <button
                  type="button"
                  aria-label={`Leave out photo ${i + 1}`}
                  className="absolute top-0 right-0 flex size-11 cursor-pointer items-start justify-end p-1.5"
                  onClick={() => leaveOut(photo)}
                >
                  <span className="flex size-6 items-center justify-center rounded-full bg-black/70 text-white">
                    <X className="size-4" aria-hidden="true" />
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
        <input
          ref={camera}
          type="file"
          accept="image/*"
          capture="environment"
          aria-label="Camera"
          className="hidden"
          onChange={(e) => {
            const photo = e.target.files?.[0];
            e.target.value = ''; // the next photo may have the same name
            if (photo) keep(photo);
          }}
        />
        <Button variant={taken.length ? 'outline' : 'default'} className="h-11" onClick={() => camera.current?.click()}>
          <Camera className="mr-2 size-4" aria-hidden="true" />
          {taken.length ? 'Take another' : 'Open the camera'}
        </Button>
        {taken.length > 0 && (
          <DialogFooter>
            <Button className="h-11" onClick={add} disabled={asking}>
              {taken.length === 1 ? 'Add this photo' : `Add ${taken.length} photos`}
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  );
}
