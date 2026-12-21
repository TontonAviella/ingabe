import { useCallback, useState } from 'react';

/** Something shown or not on the map, remembered on this device under `key`. */
export function useKeptSwitch(key: string, standard: boolean): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => {
    try {
      const kept = localStorage.getItem(key);
      return kept === null ? standard : kept === 'on';
    } catch {
      return standard;
    }
  });
  const keep = useCallback(
    (next: boolean) => {
      setOn(next);
      try {
        localStorage.setItem(key, next ? 'on' : 'off');
      } catch {
        // private window or blocked storage: the choice lasts for this visit only
      }
    },
    [key],
  );
  return [on, keep];
}
