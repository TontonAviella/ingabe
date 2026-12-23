import { useEffect, useState } from 'react';

/** Where the phone said it was (TakenHere in src/routes/postgres_routes.py, without the photo's name). */
export interface PhonePlace {
  lat: number;
  lon: number;
  error_m: number;
  at: string;
}

export type PhonePlaceNow = PhonePlace | 'finding' | 'refused' | 'unknown';

/** A moment as the clock here shows it, with its zone: "2026-12-22T17:05:31+02:00". */
export function clockHere(moment: number): string {
  const minutes = -new Date(moment).getTimezoneOffset();
  const two = (n: number) => String(Math.floor(Math.abs(n))).padStart(2, '0');
  const clock = new Date(moment + minutes * 60_000).toISOString().slice(0, 19);
  return `${clock}${minutes < 0 ? '-' : '+'}${two(minutes / 60)}:${two(minutes % 60)}`;
}

/** Follows the phone's place while `on`: the phone asks its owner the first time, and is surer from one moment to the next.
 * It is asked afresh whenever `photos` changes, for one that stands still may say it only once. `asking`: until it answers. */
export function usePhonePlace(on: boolean, photos: number): { now: PhonePlaceNow; asking: boolean } {
  const [now, setNow] = useState<PhonePlaceNow>('finding');
  const [asking, setAsking] = useState(true);
  useEffect(() => {
    if (!on) setNow('finding');
  }, [on]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: another photo is what asks again
  useEffect(() => {
    if (!on) return;
    if (!navigator.geolocation) {
      setNow('unknown');
      setAsking(false);
      return;
    }
    setAsking(true);
    const watch = navigator.geolocation.watchPosition(
      ({ coords, timestamp }) => {
        setNow({ lat: coords.latitude, lon: coords.longitude, error_m: Math.max(coords.accuracy, 1), at: clockHere(timestamp) });
        setAsking(false);
      },
      (why) => {
        setNow((was) => (why.code === why.PERMISSION_DENIED ? 'refused' : typeof was === 'object' ? was : 'unknown'));
        setAsking(false);
      },
      { enableHighAccuracy: true, timeout: 15_000 },
    );
    return () => navigator.geolocation.clearWatch(watch);
  }, [on, photos]);
  return { now, asking };
}
