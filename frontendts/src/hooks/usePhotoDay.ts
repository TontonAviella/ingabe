import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { landChanged } from '@/hooks/useFieldTaps';
import { getJson, sendJson } from '@/lib/apiJson';
import type { ServerError } from '@/lib/serverError';

/** The day a photo was flown, in the server's words (get_photo_flight_day, src/routes/field_tap_routes.py). */
export interface PhotoDay {
  /** The day a person gave (ISO), and the same in words; null until one is given. */
  flown_on: string | null;
  said: string | null;
  /** Until then, what the file or the drone's own photos say: `day` is offered for a person to take; null `day` is a
   * sentence only (a month, or no date at all). */
  file_day: { day: string | null; said: string } | null;
}

const url = (layerId: string) => `/api/layer/${layerId}/field-taps/flown-on`;

/** Refused (404, 400, 409): this layer is no photo of a farm, so it has no day to say. */
export function usePhotoDay(layerId: string) {
  return useQuery<PhotoDay, ServerError>({
    queryKey: ['photo-day', layerId],
    queryFn: () => getJson<PhotoDay>(url(layerId)),
    retry: (count, error) => !(error.status >= 400 && error.status < 500) && count < 2,
    staleTime: 60_000,
  });
}

/** Say the day this photo was flown (null: take it off). A field's flights are put in order by it everywhere. */
export function useSayPhotoDay(layerId: string) {
  const client = useQueryClient();
  return useMutation<{ flown_on: string | null }, ServerError, string | null>({
    mutationFn: (day) => sendJson(url(layerId), 'PUT', { day }),
    onSuccess: () => {
      void landChanged(client, layerId);
      return client.invalidateQueries({ queryKey: ['photo-day', layerId] });
    },
  });
}
