// A request the server refused, in the server's own words. The panels show `message` as it is: the server
// explains why (a photo still processing, objects too small for the finder), so the words are never rewritten here.

import { refusedWithoutWords } from './mapLoadError';
import { nobodyAnswered } from './serverAway';

export class ServerError extends Error {
  constructor(
    public status: number,
    message: string,
    /** the server was not there to answer (serverAway.ts) */
    public away = false,
  ) {
    super(message);
  }
}

/** What stands on the screen of a request that failed: the server's own words. What a program says of itself is no reason to anybody
 * ("Missing queryFn", 2027-01-02). */
export const inWords = (error: Error): string => (error instanceof ServerError ? error.message : 'That did not work. Try again.');

/** FastAPI's `detail` as words: a sentence as it is; a list of validation errors as their messages. */
function detailText(detail: unknown): string | null {
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail.map((item) => (item && typeof item === 'object' ? (item as { msg?: unknown }).msg : null));
    if (messages.length > 0 && messages.every((m): m is string => typeof m === 'string' && m.trim() !== '')) return messages.join('; ');
  }
  return null;
}

/** The server's own words for a failed request; without any, a plain line that names its status. */
export async function serverError(res: Response): Promise<ServerError> {
  let detail: string | null = null;
  try {
    detail = detailText((await res.json()).detail);
  } catch {
    /* not JSON: keep the status */
  }
  return new ServerError(
    res.status,
    detail ?? refusedWithoutWords(res.status),
    nobodyAnswered(res.status, res.headers.get('content-type')),
  );
}
