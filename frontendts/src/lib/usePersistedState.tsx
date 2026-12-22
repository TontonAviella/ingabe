import { useEffect, useRef, useState } from 'react';

type Json = string | number | boolean | null | Json[] | { [k: string]: Json };

/** What this browser kept under this name; `initial` when it kept nothing, or something that cannot be read back: a
 * choice kept wrong once must not stop the page from opening every time after. */
function kept<T extends Json>(storage: Storage, key: string, initial: T): T {
  const raw = storage.getItem(key);
  try {
    return raw ? (JSON.parse(raw) as T) : initial;
  } catch {
    storage.removeItem(key);
    return initial;
  }
}

export function usePersistedState<T extends Json>(
  baseKey: string,
  deps: (string | number | boolean)[],
  initial: T,
  storage: Storage = window.sessionStorage,
): [T, React.Dispatch<React.SetStateAction<T>>] {
  const storageKey = `${baseKey}:${deps.join('|')}`;

  const [value, setValue] = useState<T>(() => kept(storage, storageKey, initial));

  const activeKeyRef = useRef(storageKey);

  useEffect(() => {
    if (activeKeyRef.current !== storageKey) {
      setValue(kept(storage, storageKey, initial));
      activeKeyRef.current = storageKey;
      return;
    }

    storage.setItem(storageKey, JSON.stringify(value));
  }, [storageKey, value, initial, storage]);

  return [value, setValue];
}
