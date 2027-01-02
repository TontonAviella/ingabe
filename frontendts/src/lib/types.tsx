import type { ChatCompletionUserMessageParam } from 'openai/resources/chat/completions.mjs';

export interface MapProject {
  id: string;
  title?: string;
  maps: string[];
  created_on: string;
  most_recent_version?: {
    title?: string;
    description?: string;
    last_edited?: string;
  };
  soft_deleted_at?: string;
  // The one industry the project belongs to; farm-only controls show only in agriculture projects.
  industry?: 'agriculture' | 'telecom';
  // The signed-in user owns it: only the owner deletes or shares it (absent: not said, treat as owner).
  is_owner?: boolean;
  // The signed-in user may change it (its owner and its editors); a viewer only looks (absent: not said).
  can_edit?: boolean;
}

// GET /api/projects/ (list_user_projects, src/routes/project_routes.py). The server decides which industry the list
// shows: the one the user works in now.
export interface ProjectList {
  projects: MapProject[];
  total_pages: number;
  total_items: number; // the projects of the listed industry
  industry: NonNullable<MapProject['industry']> | null; // null: every industry (nobody has chosen)
  industry_label: string | null;
  // The user's projects in the other industries, which this list leaves out.
  other_industries: { industry: NonNullable<MapProject['industry']>; label: string; count: number }[];
}

export type ProjectState = { type: 'not_logged_in' } | { type: 'loading' } | { type: 'loaded'; projects: MapProject[] };

// Keep this in sync with backend LayerMetadata (mundi-public/src/routes/postgres_routes.py)
export interface MapLayerMetadata {
  original_filename?: string;
  original_format?: string;
  converted_to?: string;
  original_srid?: number;
  feature_count?: number;
  geometry_type?: string;
  raster_value_stats_b1?: {
    min: number;
    max: number;
  };
  pointcloud_anchor?: {
    lon: number;
    lat: number;
  };
  pointcloud_z_range?: [number, number];
  photo_inspection?: { photos?: number; on_ground?: number };
  /** A map of a drone photo's land (lib/landMaps.ts): which one, and the photo's layer. */
  analysis_kind?: string;
  source_layer_id?: string;
}

export interface MapLayer {
  id: string;
  name: string;
  path?: string;
  type: string;
  metadata?: MapLayerMetadata;
  bounds?: number[];
  geometry_type?: string;
  feature_count?: number;
  original_srid?: number;
}

export interface MapData {
  map_id: string;
  project_id: string;
  layers: MapLayer[];
  changelog: Array<{
    message: string;
    map_state: string;
    last_edited: string | null;
  }>;
}

// Note: Per-layer diffs for the map detail route have been removed.

export interface PointerPosition {
  lng: number;
  lat: number;
}

export interface PresenceData {
  value: PointerPosition;
  lastSeen: number;
}

export interface TileLayerUpdate {
  source_id: string;
  tiles: string[];
  tileSize?: number;
  maxzoom?: number;
  name: string;
  bounds?: [number, number, number, number];
}

export interface GeoJsonLayerStyle {
  /** 'point' draws dots that grow with the zoom (e.g. counted plants); polygons otherwise. */
  geometry?: 'point' | 'polygon';
  color_property?: string | null;
  stops?: Array<{ max: number; color: string }>;
  fill_opacity?: number;
  stroke_color?: string;
  stroke_width?: number;
  extrude_3d?: boolean;
  extrusion_property?: string;
  extrusion_scale?: number;
  // Shown by MapLegends (backend: src/services/h3_risk_classes.legend()).
  legend?: { title: string; items: Array<{ label: string; range?: string; color: string }> };
}

export interface GeoJsonLayerUpdate {
  source_id: string;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  geojson?: any;
  geojson_gzip_b64?: string;
  geojson_encoding?: 'identity' | 'gzip+base64';
  geojson_raw_size_bytes?: number;
  geojson_compressed_size_bytes?: number;
  geojson_transport_size_bytes?: number;
  name?: string;
  style?: GeoJsonLayerStyle;
  style_hint?: string;
  bounds?: [number, number, number, number];
}

export interface EphemeralUpdates {
  style_json: boolean;
  add_tile_layer?: TileLayerUpdate;
  add_geojson_layer?: GeoJsonLayerUpdate;
  /** The map of this photo's land that Sage shows now, in place of the one before: its newest reading, or an earlier day (ISO). */
  show_land_map?: { photo: string; kind: string; day?: string };
  /** The number of the registered parcel that Sage opens now, as a tap on it does. */
  show_parcel?: string;
}

export interface EphemeralAction {
  map_id: string;
  conversation_id: number;
  ephemeral: boolean;
  action_id: string;
  layer_id: string | null;
  action: string;
  timestamp: string;
  completed_at: string | null;
  status: 'active' | 'completed' | 'zoom_action' | 'error';
  updates: EphemeralUpdates;
  bounds?: [number, number, number, number];
  description?: string;
  error_message?: string;
}

/* tree */

export interface SelectedFeature {
  layer_id: string;
  attributes: Record<string, string>;
}

export interface MessageSendRequest {
  message: ChatCompletionUserMessageParam;
  selected_feature: SelectedFeature | null;
  viewport_bounds?: [number, number, number, number];
  client_turn_id?: string;
}

export interface MessageSendResponse {
  conversation_id: number;
  sent_message: SanitizedMessage;
  message_id: string;
  status: string;
}

/** The question card a reply of Sage was read from (AnswerCard in src/models/messages.py). */
export interface AnswerCard {
  layer_id: string;
  card_id: string;
  plot: number | null; // the plot it was asked of
}

export interface SanitizedMessage {
  id?: number; // the answer's id: what a 👍/👎 points at
  role: string;
  content?: string;
  has_tool_calls: boolean; // words said on the way to a step, not the answer
  map_id?: string; // Associates the message with a specific map version
  conversation_id?: number; // Associates the message with a specific conversation
  created_at?: string; // Timestamp from backend for proper ordering of messages
  card?: AnswerCard | null;
}

export interface MessagesListResponse {
  map_id: string;
  messages: SanitizedMessage[];
}

export interface LayerInfo {
  layer_id: string;
  name: string;
  type: string;
  geometry_type: string | null;
  feature_count: number | null;
}

export interface LayerDiff {
  added_layers: LayerInfo[];
  removed_layers: LayerInfo[];
}

/** One piece of an answer while Sage writes it (StreamingTokenPayload in src/routes/websocket.py). */
export interface AnswerPiece {
  conversation_id: number;
  turn_id: string | null;
  token: string;
  piece: number; // its place in the answer, from 0
  done: boolean;
}

export interface MapNode {
  map_id: string;
  messages: SanitizedMessage[];
  fork_reason: string | null;
  created_on: string;
  diff_from_previous: LayerDiff | null;
}

export interface MapTreeResponse {
  project_id: string;
  tree: MapNode[];
}

export interface Conversation {
  id: number;
  project_id: string;
  owner_uuid: string;
  title?: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  first_message_map_id?: string;
}
