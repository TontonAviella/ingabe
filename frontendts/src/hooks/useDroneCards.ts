import { apiFetch } from '@mundi/ee';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { type Corner, type LandFacts, landChanged } from '@/hooks/useFieldTaps';
import { getJson, sendJson } from '@/lib/apiJson';
import type { AnswerDownload, AnswerTerm, AskSage, CardAnswerCore } from '@/lib/cardAnswer';
import { askAgainIn, askWhileAway } from '@/lib/serverAway';
import { type ServerError, serverError } from '@/lib/serverError';

// Shapes returned by src/routes/drone_card_routes.py. Every word, number and
// status is decided on the server (src/services/drone_cards.py); the panel only shows them.

export interface DroneCard {
  id: string;
  service: number;
  service_name: string;
  question: string;
  preview: string;
  status: 'ready' | 'partly' | 'working' | 'needs_flight' | 'needs_camera' | 'cant_tell' | 'to_build' | 'learn';
  status_label: string;
  /** Its answer changed since this reader last looked. */
  new?: boolean;
  /** Nothing is known until a person who may change this map asks for it. */
  must_ask?: boolean;
}

export interface DroneDeck {
  photo: {
    summary: string;
    layer_id: string;
    name: string;
    place: string | null;
    area_ha: number | null;
    resolution_cm: number | null;
    camera: 'colour' | 'multispectral';
    camera_label: string;
    bounds: [number, number, number, number];
    photos_here: number;
  };
  for_you: DroneCard[];
  /** Every question's id, best first, in an order that stays the same from visit to visit. */
  order?: string[];
  /** What this photo cannot tell: the questions' ids under the reason, each reason once. */
  later?: { why: string; cards: string[] }[];
  services: { service: number; name: string; cards: DroneCard[] }[];
  /** Questions for Sage built from what this photo shows. */
  ask_sage: AskSage[];
  seed: number;
}

/** The plots drawn for an answer, as a list beside the map (src/services/stand_count.py). */
export interface PlotListData {
  /** What the bar and the value of a row say. */
  columns: [string, string];
  /** `share`: the plot against the largest one (its colour and the length of its bar). */
  rows: {
    number: number;
    name: string;
    /** What it is known by, whatever its name: "Plot 5", "Parcel 1554". */
    called: string;
    /** Its whole number in the land register, where the photo's answers go by its registered parcels. */
    upi?: string | null;
    share: number;
    rate: string | null;
    value: string;
    /** What else is known of the plot ("about 6,900 plants"). */
    more?: string;
    /** What the plot's own card in Fields says (the list of every plot only). */
    facts?: LandFacts;
    /** The farm's own name for it. */
    own_name?: string | null;
    /** The reader's own field, which Fields shows and draws itself: its id there. */
    field_id?: string | null;
    /** Its plants are being counted now: none are known yet. */
    counting?: boolean;
    /** A person moved its line; Ingabe's own is kept. */
    line_moved?: boolean;
    /** Why its size is not the one Ingabe measured. */
    size_note?: string | null;
  }[];
  /** Plots with no value, under the reason why. */
  apart: { label: string; plots: { number: number; name: string }[] }[];
}

/** A place a close look saw up close, 40 by 40 metres. */
export interface SeenPlace {
  /** The letter of its mark on the land. */
  mark: string;
  name: string;
  lon: number;
  lat: number;
  /** The ground its picture shows. */
  ground: GeoJSON.Polygon;
  picture: string;
  said: { label: string; text: string }[];
}

/** What an AI model saw on the photo when a person asked for a close look (src/services/close_look.py), or how that stands. */
export interface CloseLook {
  /** 'failed': one was asked for and gave no answer. 'spent': no more are taken today. */
  state: 'ready' | 'working' | 'none' | 'failed' | 'spent';
  /** Where a person asks for one. */
  href: string;
  /** What someone should check on the ground. */
  checks: string[];
  places: SeenPlace[];
}

export interface DroneCardAnswer extends DroneCard, CardAnswerCore {
  overlay: {
    kind: 'bare' | 'attention' | 'good' | 'outline' | 'plots' | 'plot_groups' | 'crop_map' | 'plot_flags' | 'plant_density';
    legend: string;
    /** One entry per class drawn (a crop map); the key picks its colour. */
    legend_items?: { key: string; label: string; count: number }[];
    geojson: GeoJSON.FeatureCollection;
    /** The photo with holes at the plots that matter: drawn dark so they stand out. */
    spotlight?: GeoJSON.FeatureCollection | null;
    /** Exact spots measured inside those plots (bare soil), drawn bright. */
    spots?: GeoJSON.FeatureCollection;
    spots_legend?: string;
  } | null;
  plot_list?: PlotListData | null;
  terms: AnswerTerm[];
  downloads: AnswerDownload[];
  ask_sage: AskSage[];
  /** A document the reader can add (soil lab report, harvest records) to answer with their own numbers. */
  upload: { label: string; href: string; accept: string; takes?: string } | null;
  /** The farm's documents this card reads; `href` removes one for good (DELETE). */
  documents?: { id: string; label: string; detail: string; href: string }[];
  /** Plots the reader can say the real crop of; href has a {number} slot. */
  field_check: {
    title: string;
    detail: string;
    plots: { id: string; number: number; title: string; detail: string; lon: number; lat: number; picture?: string }[];
    options: { id: string; label: string; alone?: boolean }[];
    /** How many crops one plot can hold when they grow mixed. */
    max_crops: number;
    href: string;
    checked: number;
  } | null;
  /** What a person can put right in the plots, where they are listed (field_outlines). */
  put_right?: PutRight | null;
  look?: CloseLook | null;
}

export interface PutRight {
  /** Where a correction is sent; it has a {number} slot. */
  href: string;
  /** Whether a plot's line can be moved here. */
  lines: boolean;
  crops: { id: string; label: string; alone?: boolean }[];
  most_crops: number;
  /** A sharp photo: its plots are counted without anyone asking; `counting` while that is going on. */
  counted_by_itself: boolean;
  counting: boolean;
  /** Plots a person took off, which can be put back. */
  taken_off: { number: number; name: string }[];
}

/** What the server read in an added document. */
export interface FarmRecordResult {
  id: string;
  kind: 'soil_report' | 'harvest_records' | 'other';
  title: string | null;
  soil_samples: number;
  harvests: number;
  warnings: string[];
}

// While a card is still being worked out on the server, ask again at this pace.
const WORKING_REFRESH_MS = 15_000;

/** The deck for a photo; another seed picks other wordings and another mix of questions. */
export function useDroneDeck(layerId: string | null, seed: number) {
  return useQuery<DroneDeck, ServerError>({
    queryKey: ['drone-cards', layerId, seed],
    queryFn: () => getJson<DroneDeck>(`/api/layer/${layerId}/cards?seed=${seed}`),
    placeholderData: (previous) => previous,
    enabled: !!layerId,
    staleTime: 10 * 60 * 1000,
    retry: (count, error) => askWhileAway(count, error) || (error.status === 409 && count < 20),
    retryDelay: (count, error) => (error.status === 409 ? 15_000 : askAgainIn(count)),
    refetchInterval: (query) =>
      query.state.data?.services.some((service) => service.cards.some((card) => card.status === 'working')) ? WORKING_REFRESH_MS : false,
  });
}

export function useDroneCardAnswer(layerId: string | null, cardId: string | null, seed: number) {
  return useQuery<DroneCardAnswer, ServerError>({
    queryKey: ['drone-card-answer', layerId, cardId, seed],
    queryFn: () => getJson<DroneCardAnswer>(`/api/layer/${layerId}/cards/${cardId}?seed=${seed}`),
    enabled: !!layerId && !!cardId,
    staleTime: 10 * 60 * 1000,
    retry: askWhileAway,
    refetchInterval: ({ state: { data } }) =>
      data?.progress || data?.put_right?.counting || data?.look?.state === 'working' ? WORKING_REFRESH_MS : false,
  });
}

/** Add a soil lab report or harvest records; the photo's cards are asked again once it is read. */
export function useAddFarmRecord(layerId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<FarmRecordResult, ServerError, { href: string; file: File }>({
    retry: false, // read once per click: a refused document is refused again, a second reading costs money or adds it twice
    mutationFn: async ({ href, file }) => {
      const body = new FormData();
      body.append('file', file);
      // Reading a document takes the vision model about 10 seconds; give it more than the usual 30 s limit.
      const res = await apiFetch(href, { method: 'POST', body, signal: AbortSignal.timeout(120_000) });
      if (!res.ok) throw await serverError(res);
      return res.json();
    },
    onSuccess: () => {
      void landChanged(queryClient, layerId); // its rows are offered on the field panel too, to be linked to their fields
    },
  });
}

/** Remove an uploaded document for good; its rows leave the answers and the fields they were linked to. */
export function useRemoveFarmRecord(layerId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<{ removed: string; file_deleted: boolean }, ServerError, string>({
    mutationFn: async (href) => {
      const res = await apiFetch(href, { method: 'DELETE' });
      // "no such document": it is already gone (a second tap, another tab), which is what was asked for
      if (res.status === 404) return { removed: '', file_deleted: true };
      if (!res.ok) throw await serverError(res);
      return res.json();
    },
    // also after a refusal: "no such document" means the list on screen is old
    onSettled: () => {
      void landChanged(queryClient, layerId);
    },
  });
}

/** Say what really grows in a plot; every card of the photo is asked again. */
export function useCheckPlot(layerId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<void, ServerError, { href: string; number: number; crops: string[] }>({
    mutationFn: async ({ href, number, crops: [crop, ...also] }) => {
      await sendJson(href.replace('{number}', String(number)), 'POST', { crop, also });
    },
    // also when it was refused: the photo may go by other land since this list was read
    onSettled: () => landChanged(queryClient, layerId, 'drone-card-answer'),
  });
}

/** Put a plot right: its line, its name, or that it is no field. Only what is given changes; null (or false)
 * takes a correction back. Every answer, Sage and the downloads then follow. */
export function usePutRight(layerId: string | null) {
  const queryClient = useQueryClient();
  return useMutation<void, ServerError, { href: string; number: number; line?: Corner[] | null; off?: boolean; name?: string | null }>({
    mutationFn: async ({ href, number, ...right }) => {
      await sendJson(href.replace('{number}', String(number)), 'PATCH', right);
    },
    // also when it was refused: the photo may go by other land since this list was read
    onSettled: () => landChanged(queryClient, layerId, 'drone-card-answer'),
  });
}
