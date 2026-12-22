import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { getJson, sendJson } from '@/lib/apiJson';
import type { ServerError } from '@/lib/serverError';
import type { GroundCloseLook, InspectionCloseLooks, PhotoCloseLook } from '@/lib/towerContract';

// Opening a map or a photo only reads the close look kept for it. It is started by a person asking for it
// (useAskCloseLook; components/AskCloseLook.tsx), because it sends pictures of their land to a model outside Ingabe.
// What one saw on a farm photo is an answer like any other (useDroneCards). 404: not available here (another industry,
// not a photo), final.

const POLL_MS = 5_000;
const final = (count: number, error: ServerError) => !(error.status >= 400 && error.status < 500) && count < 2;

const photoLookUrl = (layerId: string, sha256: string) =>
  `/api/towers/layer/${encodeURIComponent(layerId)}/photos/${encodeURIComponent(sha256)}/close-look`;
const photoLookKey = (layerId: string, sha256: string) => ['close-look-photo', layerId, sha256];
const inspectionLookUrl = (layerId: string) => `/api/towers/layer/${encodeURIComponent(layerId)}/close-look`;
const inspectionLookKey = (layerId: string | null) => ['close-look-inspection', layerId];
const groundLookUrl = (layerId: string, sha256: string) =>
  `/api/layer/${encodeURIComponent(layerId)}/photos/${encodeURIComponent(sha256)}/close-look`;
const groundLookKey = (layerId: string, sha256: string) => ['close-look-ground', layerId, sha256];

/** Ask for a close look (POST: safe to repeat, a kept or running look is never started twice). `then`: what shows how it
 * stands is brought up to date with the server's reply, and until it is the button is not back. */
function useAskCloseLook(url: string, then: (client: QueryClient, look: unknown) => unknown) {
  const client = useQueryClient();
  return useMutation<unknown, ServerError, void>({
    mutationFn: () => sendJson(url, 'POST', {}),
    retry: false, // asked once per click: it costs money and sends pictures out
    onSuccess: (look) => then(client, look),
  });
}
export const useStartPhotoCloseLook = (layerId: string, sha256: string) =>
  useAskCloseLook(photoLookUrl(layerId, sha256), (client, look) => client.setQueryData(photoLookKey(layerId, sha256), look));
export const useStartInspectionCloseLook = (layerId: string) =>
  useAskCloseLook(inspectionLookUrl(layerId), (client, look) => client.setQueryData(inspectionLookKey(layerId), look));
/** At a farm photo: its question in the list, and the answer that is open, say how it stands. */
export const useStartFarmCloseLook = (layerId: string, href: string) =>
  useAskCloseLook(href, (client) =>
    Promise.all(['drone-cards', 'drone-card-answer'].map((key) => client.invalidateQueries({ queryKey: [key, layerId] }))),
  );
export const useStartGroundCloseLook = (layerId: string, sha256: string) =>
  useAskCloseLook(groundLookUrl(layerId, sha256), (client, look) => client.setQueryData(groundLookKey(layerId, sha256), look));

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

/** The close look at one photo taken on the ground (a phone photo of a farm); 404 where it is not offered. */
export function useGroundCloseLook(layerId: string, sha256: string) {
  return useQuery<GroundCloseLook, ServerError>({
    queryKey: groundLookKey(layerId, sha256),
    queryFn: () => getJson<GroundCloseLook>(groundLookUrl(layerId, sha256)),
    retry: final,
    refetchInterval: (query) => (query.state.data?.state === 'working' ? POLL_MS : false),
    staleTime: 60_000,
  });
}
