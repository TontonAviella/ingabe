// Small things this browser remembers by name: which map of a land shows, which day of it was seen last.

export function readKept<T>(key: string): Record<string, T> {
  try {
    const kept = JSON.parse(localStorage.getItem(key) ?? '{}');
    return kept && typeof kept === 'object' ? kept : {};
  } catch {
    return {}; // blocked storage or an unreadable value: as on a first visit
  }
}

export function keepIt(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // private window or blocked storage: it lasts for this visit only
  }
}
