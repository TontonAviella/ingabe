import { askAgain } from './serverAway';

export type ProjectViewLoadState<T> =
  | { kind: 'error'; message: string }
  | { kind: 'loading' }
  | { kind: 'ready'; project: T; versionId: string };

const isGone = (error: unknown) => error instanceof Error && / not found$/.test(error.message);

export function shouldRetryProjectQuery(failureCount: number, error: unknown): boolean {
  return !isGone(error) && askAgain(failureCount, error);
}

/** A map that is open stays open when reading it again fails; only one that is gone is taken away. */
export function getProjectViewLoadState<T>(
  project: T | undefined,
  versionId: string | null,
  projectError: unknown,
  mapError: unknown,
  mapIsHere = false,
): ProjectViewLoadState<T> {
  const error = projectError ?? mapError;
  const open = project && versionId && mapIsHere;
  if (error && !(open && !isGone(projectError) && !isGone(mapError))) {
    return {
      kind: 'error',
      message: error instanceof Error ? error.message : 'Unknown error',
    };
  }
  if (!project || !versionId) return { kind: 'loading' };
  return { kind: 'ready', project, versionId };
}
