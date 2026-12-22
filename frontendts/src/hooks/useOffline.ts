import { useEffect, useState } from 'react';

/** true while the browser itself says it has no connection. (A phone with one bar believes it is online: requests that
 * get no answer are told apart in lib/mapLoadError.) */
export function useOffline(): boolean {
  const [offline, setOffline] = useState(!navigator.onLine);
  useEffect(() => {
    const look = () => setOffline(!navigator.onLine);
    window.addEventListener('offline', look);
    window.addEventListener('online', look);
    return () => {
      window.removeEventListener('offline', look);
      window.removeEventListener('online', look);
    };
  }, []);
  return offline;
}
