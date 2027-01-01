import { apiFetch } from '@mundi/ee';
import { serverError } from '@/lib/serverError';

// JSON requests to the app's own API. A refused request throws a ServerError carrying the server's own words.

export async function getJson<T>(url: string): Promise<T> {
  const res = await apiFetch(url);
  if (!res.ok) throw await serverError(res);
  return res.json();
}

/** Sends `body` as JSON and returns the server's JSON answer (undefined for 204 No Content). */
export async function sendJson<T>(url: string, method: 'POST' | 'PUT' | 'PATCH', body: unknown): Promise<T> {
  return requestJson(url, { method, body: JSON.stringify(body) });
}

/** A request written out in full (a DELETE, a POST that says nothing), its answer as sendJson gives it. */
export async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await apiFetch(url, init?.body ? { headers: { 'Content-Type': 'application/json' }, ...init } : init);
  if (!res.ok) throw await serverError(res);
  return res.status === 204 ? (undefined as T) : res.json();
}
