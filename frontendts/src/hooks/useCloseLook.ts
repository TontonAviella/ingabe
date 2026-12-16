import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { getJson, sendJson } from '@/lib/apiJson';
import type { ServerError } from '@/lib/serverError';
import type { FieldCloseLook, InspectionCloseLooks, PhotoCloseLook } from '@/lib/towerContract';

// Opening a map or a photo only reads the close look kept for it. It is started by a person asking for it
// (useStartCloseLook; components/AskCloseLook.tsx), because it sends pictures of their land to a model outside Ingabe.
// 404: not available here (another industry, not a photo), final.

const POLL_MS = 5_000;
const final = (count: number, error: ServerError) => !(error.status >= 400 && error.status < 500) && count < 2;

const photoLookUrl = (layerId: string, sha256: string) =>
  `/api/towers/layer/${encodeURIComponent(layerId)}/photos/${encodeURIComponent(sha256)}/close-look`;
const photoLookKey = (layerId: string, sha256: string) => ['close-look-photo', layerId, sha256];
const inspectionLookUrl = (layerId: string) => `/api/towers/layer/${encodeURIComponent(layerId)}/close-look`;
const inspectionLookKey = (layerId: string | null) => ['close-look-inspection', layerId];
const fieldLookUrl = (layerId: string) => `/api/layer/${encodeURIComponent(layerId)}/close-look`;
const fieldLookKey = (layerId: string | null) => ['close-look-field', layerId];

/** Ask for a close look (POST: safe to repeat, a kept or running look is never started twice). */
export function useStartCloseLook(url: string, queryKey: (string | null)[]) {
  const client = useQueryClient();
  return useMutation<unknown, ServerError, void>({
    mutationFn: () => sendJson(url, 'POST', {}),
    retry: false, // asked once per click: it costs money and sends pictures out
    onSuccess: (look) => client.setQueryData(queryKey, look),
  });
}
export const useStartPhotoCloseLook = (layerId: string, sha256: string) =>
  useStartCloseLook(photoLookUrl(layerId, sha256), photoLookKey(layerId, sha256));
export const useStartInspectionCloseLook = (layerId: string) => useStartCloseLook(inspectionLookUrl(layerId), inspectionLookKey(layerId));
export const useStartFieldCloseLook = (layerId: string) => useStartCloseLook(fieldLookUrl(layerId), fieldLookKey(layerId));

/** The close look kept for one inspection photo. */
export function usePhotoCloseLook(layerId: string, sha256: string) {
  return useQuery<PhotoCloseLook, ServerError>({
    queryKey: photoLookKey(layerId, sha256),
    queryFn: () => getJson<PhotoCloseLook>(photoLookUrl(layerId, sha256)),
    retry: final,
    refetchInterval: (query) => (query.state.data?.status === 'working' || query.state.data?.counting ? POLL_MS : false),
    staleTime: 60_000,
  });
}

/** The close looks of an inspection's photos, for the map. */
export function useInspectionCloseLooks(layerId: string | null) {
  return useQuery<InspectionCloseLooks, ServerError>({
    queryKey: inspectionLookKey(layerId),
    queryFn: () => getJson<InspectionCloseLooks>(inspectionLookUrl(layerId as string)),
    enabled: !!layerId,
    retry: final,
    refetchInterval: (query) => (query.state.data?.running ? POLL_MS : false),
    staleTime: 60_000,
  });
}

/** The close look at a drone photo (a farm orthomosaic), for the map. */
export function useFieldCloseLook(layerId: string | null) {
  return useQuery<FieldCloseLook, ServerError>({
    queryKey: fieldLookKey(layerId),
    queryFn: () => getJson<FieldCloseLook>(fieldLookUrl(layerId as string)),
    enabled: !!layerId,
    retry: final,
    refetchInterval: (query) => (query.state.data?.status === 'working' ? POLL_MS : false),
    staleTime: 60_000,
  });
}
