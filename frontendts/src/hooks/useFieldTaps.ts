import { apiFetch } from '@mundi/ee';
import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { getJson, sendJson } from '@/lib/apiJson';
import { type ServerError, serverError } from '@/lib/serverError';

// Shapes returned by src/routes/field_tap_routes.py. The outlines, their areas, the number of corrections allowed
// and the words about what was measured are all decided on the server (src/services/field_taps.py).

export interface Tap {
  lon: number;
  lat: number;
  /** false: "not this part" */
  add: boolean;
}

export interface TapOutline {
  /** Which of the model's three outlines this is (0, 1, 2); sent back to correct or keep it. */
  choice: number;
  geometry: GeoJSON.Polygon;
  area_ha: number;
}

export interface KeptOutline {
  id: string;
  /** The field's number on this photo; it never changes and is never given to another field. */
  number: number;
  /** A point inside the outline, [longitude, latitude]. */
  centre: [number, number];
  geometry: GeoJSON.Polygon;
  area_ha: number;
  corrections: number;
  /** true: the reader moved the line by hand; the area is of their line, not the model's. */
  by_hand?: boolean;
  /** The farm's own name for the field ("Block A"), when the reader gave one. Said with the number, never instead. */
  name?: string;
  kept_at: string;
  /** Share of the field under living green plants (0..1), or why it was not measured. Missing until measured. */
  green_cover?: { share: number | null; why_not: string | null };
  facts?: LandFacts;
}

/** What is known of a field or a plot, in the words the cards and Sage use too (src/services/field_facts.py). */
export interface LandFacts {
  name?: string;
  area_said: string;
  plants_said: string | null;
  /** Why there is no number; `plants_said` then says it in words. */
  no_number?: string | null;
  /** What a person said grows there ("beans and Irish potato"), and the same as crop ids, main crop first. */
  crops_said?: string | null;
  crops?: string[];
  checked_said: string | null;
  health_said?: string | null;
  health_note?: string | null;
  temperature_said?: string | null;
  temperature_note?: string | null;
  /** What the photo's kept satellite view says of this land: its own NDVI where it holds enough whole 10 m squares, and
   * the soil moisture of the 100 m square it sits in. Missing until a view is kept. */
  satellite_said?: string | null;
  soil_said?: string | null;
  soil_note?: string | null;
  records_said?: string[];
  /** The same outline on the other flights of its place, oldest first, this photo's line among them. */
  flights?: FieldFlight[];
}

/** One flight of a field, as the server says it (src/services/field_flights.py). */
export interface FieldFlight {
  /** ISO day. `flown`: the reader gave it as the flight day; otherwise it is the day the photo was added. */
  day: string;
  flown: boolean;
  day_said: string;
  photo: string;
  this: boolean;
  /** false: nothing is said for this flight (a colour picture, or still being measured). */
  measured: boolean;
  said: string;
}

/** A row of the farm's documents (a lab sample, a harvest) and the kept field it is linked to, if any. */
export interface FieldRecordRow {
  key: string;
  kind: 'soil' | 'harvest';
  /** What the document calls it. Its numbers are the document's own, not the photo's field numbers. */
  label: string;
  value: string;
  document: string;
  /** The row as every surface says it once linked. */
  said: string;
  field: number | null;
  field_id: string | null;
  /** 'document': the position printed in the document lies in the field. 'person': someone said so. */
  by: 'document' | 'person' | null;
  /** A field the reader may confirm; never applied by the app. */
  suggest_id: string | null;
  suggest_why: string | null;
  note: string | null;
}

/** A corner of an outline as [longitude, latitude]. */
export type Corner = [number, number];

/** How far the server is with making outlines possible on a photo; it does this by itself, one photo at a time. */
export interface FieldPreparing {
  /** failed: the server tries again later by itself; gave_up: it does not. */
  state: 'waiting' | 'running' | 'failed' | 'gave_up';
  parts_done: number;
  parts: number;
  minutes_left: number | null;
}

export interface FieldTapState {
  prepared: boolean;
  /** Present while the photo is not prepared yet. */
  preparing?: FieldPreparing;
  windows: number;
  max_corrections: number;
  measured: string;
  /** What the green cover figure is and how it was measured, written by the server. */
  cover_measured: string;
  /** true while the server is measuring green cover for kept fields in the background: ask again soon. */
  cover_filling?: boolean;
  kept: KeptOutline[];
  /** What can be said to grow in a field, and how many crops one field can hold. */
  crop_options?: { id: string; label: string; alone?: boolean }[];
  max_crops?: number;
  /** The day this photo was flown, as the reader gave it (ISO); null until given. */
  flown_on?: string | null;
  /** What the photo's own file says of its day, in the server's words, while the reader has given none: `day` (ISO)
   * is offered for the reader to take as the flight day; null `day` is a sentence only (a month, or no date at all). */
  file_day?: { day: string | null; said: string } | null;
  /** How the flights of a field are to be read, written by the server. */
  flights_note?: string;
  /** Photos of this place added the same day as this one, with no flight day given: not known to be other flights. */
  photos_not_told_apart?: number;
  /** true while another flight of these fields is being measured in the background: ask again soon. */
  flights_measuring?: boolean;
  /** true on a sharp photo: its fields are counted without anyone asking, and the counts made by hand do not apply. */
  counts_by_itself?: boolean;
  /** true while those counts are being made in the background: ask again soon. */
  plants_counting?: boolean;
  /** How many taps on this photo ended without a kept outline. */
  turned_down: number;
}

/** Why a tap ended without a kept outline; the server's list (field_taps.TURN_DOWN_REASONS). */
export type TurnDownReason = 'none_of_these' | 'started_again' | 'closed' | 'no_outline';

const url = (layerId: string) => `/api/layer/${layerId}/field-taps`;

/** What the photo offers before the first tap. 404: outlines from taps are not available here, final. */
export function useFieldTapState(layerId: string | null) {
  return useQuery<FieldTapState, ServerError>({
    queryKey: ['field-taps', layerId],
    queryFn: () => getJson<FieldTapState>(url(layerId as string)),
    enabled: !!layerId,
    retry: (count, error) => !(error.status >= 400 && error.status < 500) && count < 2,
    staleTime: 60_000,
    // green cover of fields kept earlier is measured in the background: ask again until the server says it is done
    // so is a field's outline on the other flights of its place; that stops being asked after a few minutes, since a
    // flight that cannot be read stays "being measured"
    refetchInterval: (query) =>
      query.state.data?.preparing
        ? { waiting: 10_000, running: 5_000, failed: 60_000, gave_up: false as const }[query.state.data.preparing.state]
        : query.state.data?.cover_filling || query.state.data?.plants_counting
          ? 3_000
          : query.state.data?.flights_measuring && query.state.dataUpdateCount < 40
            ? 8_000
            : false,
  });
}

/** left_out: first-tap choices the server did not offer because they ran along the edge of what was read. */
export function outlinesFor(layerId: string, taps: Tap[], pick: number | null): Promise<{ outlines: TapOutline[]; left_out?: number }> {
  return sendJson(`${url(layerId)}/outline`, 'POST', { taps, pick });
}

/** Tell the server these taps ended without a kept outline, so kept and turned-down taps can be counted. */
export function turnDown(layerId: string, taps: Tap[], pick: number | null, reason: TurnDownReason): Promise<unknown> {
  return sendJson(`${url(layerId)}/turned-down`, 'POST', { taps, pick, reason });
}

/** A hand-moved line as the server holds it. `tidied`: the line crossed itself and the server cut the loops away;
 * `geometry` is then the line to draw in place of the one sent. */
export interface MovedLine {
  area_ha: number;
  geometry: GeoJSON.Polygon;
  tidied?: boolean;
}

/** The area of an outline whose line the reader moved by hand; rejects with the server's reason when it is no outline.
 * `from`: what the line was, the tap an outline was made from or the outline already on the map. */
export function measureMovedLine(
  layerId: string,
  from: { first_tap: Tap } | { was: GeoJSON.Polygon },
  moved: Corner[],
): Promise<MovedLine> {
  return sendJson(`${url(layerId)}/moved-line`, 'POST', { ...from, moved });
}

/** A tap on a plant or on something that is not one, as longitude and latitude. */
export interface Place {
  lon: number;
  lat: number;
}

/** The reader's crop in one kept field (src/services/my_crop.py). */
export interface MyCropFound {
  my_crop: number;
  other_plants: number;
  other_green: number;
  /** The share of the field in ground where single plants can be told apart (0..1). */
  counted_share: number;
  per_ha: number | null;
  /** How it was measured and what was not, written by the server. */
  measured: string;
  /** Points with kind_code 0 my crop, 1 other plant, 2 other green. */
  points: GeoJSON.FeatureCollection;
}

/** The plants of the reader's crop in a kept field, or `working` while the server reads the field: ask again. */
export function countMyCrop(
  layerId: string,
  fieldId: string,
  crop: Place[],
  other: Place[],
): Promise<MyCropFound | { working: true; done: number; total: number }> {
  return sendJson(`${url(layerId)}/kept/${fieldId}/my-crop`, 'POST', { crop, other });
}

/** What the reader's own checks of the plant count say for a field (src/services/count_check.py). */
export interface CountChecked {
  parts: number;
  app: number;
  you: number;
  wrong: number;
  missed: number;
  /** The same, as a sentence written by the server. */
  said: string;
}

/** One part of a field, chosen by the server, with the plants the count holds there. */
export interface SquareToCheck {
  /** The part's place on the photo's grid, sent back with the check. */
  square: [number, number];
  /** Each plant as [longitude, latitude]; a ring that is not a plant is named by its place in this list. */
  plants: [number, number][];
  app: number;
  /** Names this list of plants; sent back with the check, which is kept only against the list that was shown. */
  plants_mark: string;
  /** The part of the square that lies in the field: plants are counted there and nowhere else. */
  part: GeoJSON.Polygon | GeoJSON.MultiPolygon;
  side_m: number;
  squares_in_field: number;
  checked: CountChecked | null;
  measured: string;
}

export interface CheckedSquare {
  app: number;
  you: number;
  wrong: number;
  missed: number;
}

const checkUrl = (layerId: string, fieldId: string) => `${url(layerId)}/kept/${fieldId}/count-check`;

/** What the reader's checks say for a kept field; `checked` is null when none was made. */
export function useCountChecked(layerId: string | null, fieldId: string | null) {
  return useQuery<{ checked: CountChecked | null; measured: string }, ServerError>({
    queryKey: ['field-count-check', layerId, fieldId],
    queryFn: () => getJson(checkUrl(layerId as string, fieldId as string)),
    enabled: !!layerId && !!fieldId,
    retry: false,
  });
}

/** The part of the field to check next: the app's choice. It stays the same until its check is kept. */
export function squareToCheck(layerId: string, fieldId: string): Promise<SquareToCheck> {
  return sendJson(`${checkUrl(layerId, fieldId)}/square`, 'POST', {});
}

/** Keep the reader's check of one part: the rings that are not plants and the plants that got no ring. */
export function keepCountCheck(
  layerId: string,
  fieldId: string,
  square: [number, number],
  shown: string,
  wrong: number[],
  missed: Place[],
): Promise<{ here: CheckedSquare; checked: CountChecked | null; measured: string }> {
  return sendJson(checkUrl(layerId, fieldId), 'POST', { square, shown, wrong, missed });
}

const recordsUrl = (layerId: string) => `${url(layerId)}/records`;

/** Every row of the farm's documents with the field it is linked to. */
export function useFieldRecords(layerId: string | null) {
  return useQuery<{ rows: FieldRecordRow[]; not_linked: number }, ServerError>({
    queryKey: ['field-records', layerId],
    queryFn: () => getJson(recordsUrl(layerId as string)),
    enabled: !!layerId,
    retry: false,
  });
}

/** The reader says a document row is this field (`linked`), or is not. The cards and Sage read the same link. */
export function useLinkFieldRecord(layerId: string | null) {
  const client = useQueryClient();
  return useMutation<{ row: string; field: number | null }, ServerError, { row: string; field_id: string; linked: boolean }>({
    mutationFn: (body) => sendJson(`${recordsUrl(layerId as string)}/link`, 'POST', body),
    onSuccess: () => landChanged(client, layerId),
  });
}

const ABOUT_THE_LAND = ['field-taps', 'field-records', 'drone-cards', 'drone-card-answer'];

/** Something about a field or a plot changed: the Fields panel, the documents linked to it, the questions and their
 * answers all say it, so all are asked again. Resolves once `first` is back: what is on the screen then follows without
 * a moment of the old in between, and does not wait for the rest. */
export function landChanged(client: QueryClient, layerId: string | null, first: 'field-taps' | 'drone-card-answer' = 'field-taps') {
  const again = (key: string) => client.invalidateQueries({ queryKey: [key, layerId] });
  for (const key of ABOUT_THE_LAND) if (key !== first) void again(key);
  return again(first);
}

export function useKeepOutline(layerId: string | null) {
  const client = useQueryClient();
  // no pick: the reader drew the field themselves around their tap, and `moved` is their line
  return useMutation<KeptOutline, ServerError, { taps: Tap[]; pick: number | null; moved?: Corner[] }>({
    mutationFn: (body) => sendJson<KeptOutline>(`${url(layerId as string)}/kept`, 'POST', body),
    onSuccess: () => landChanged(client, layerId),
  });
}

/** Move the line of a kept field to its true edge. It keeps its number, name and crop; its size and count follow. */
export function useMoveFieldLine(layerId: string | null) {
  const client = useQueryClient();
  return useMutation<KeptOutline, ServerError, { id: string; moved: Corner[] }>({
    mutationFn: ({ id, moved }) => sendJson<KeptOutline>(`${url(layerId as string)}/kept/${id}/line`, 'PUT', { moved }),
    onSuccess: () => landChanged(client, layerId),
  });
}

/** Say the day this photo was flown (null: take it off). A field's flights are put in order by it everywhere. */
export function useSayFlownOn(layerId: string | null) {
  const client = useQueryClient();
  return useMutation<{ flown_on: string | null }, ServerError, string | null>({
    mutationFn: (day) => sendJson(`${url(layerId as string)}/flown-on`, 'PUT', { day }),
    onSuccess: () => landChanged(client, layerId),
  });
}

/** Give a kept field the farm's own name (empty: take it off). The cards and Sage then say it too. */
export function useNameField(layerId: string | null) {
  const client = useQueryClient();
  return useMutation<KeptOutline, ServerError, { id: string; name: string }>({
    mutationFn: ({ id, name }) => sendJson<KeptOutline>(`${url(layerId as string)}/kept/${id}/name`, 'PUT', { name }),
    onSuccess: () => landChanged(client, layerId),
  });
}

/** Say what grows in a kept field, the main crop first (empty: take it off). The cards and Sage then say it too. */
export function useNameCrops(layerId: string | null) {
  const client = useQueryClient();
  return useMutation<{ number: number; crops: string[] }, ServerError, { id: string; crops: string[] }>({
    mutationFn: ({ id, crops }) => sendJson(`${url(layerId as string)}/kept/${id}/crops`, 'PUT', { crops }),
    onSuccess: () => landChanged(client, layerId),
  });
}

export function useRemoveOutline(layerId: string | null) {
  const client = useQueryClient();
  return useMutation<void, ServerError, string>({
    mutationFn: async (id) => {
      const res = await apiFetch(`${url(layerId as string)}/kept/${id}`, { method: 'DELETE' });
      if (!res.ok) throw await serverError(res);
    },
    onSuccess: () => landChanged(client, layerId),
  });
}
