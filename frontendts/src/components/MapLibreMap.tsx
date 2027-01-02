import { apiFetch } from '@mundi/ee';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import legendSymbol, { type RenderElement } from 'legend-symbol-ts';
import { TroubleBox } from '@/components/Trouble';
import { sendWhenFree } from '@/lib/askInTurn';
import { useMayEdit } from '@/lib/mayEdit';
import { CLICK_FILL, injectOverridesIntoStyle, useLayerPaintOverrides } from '../hooks/useLayerPaintOverrides';
import { BASEMAP_SOURCE_IDS, chosenBackground, keepBackground, onBackground } from '../lib/background';
import { changeStyle, StyleBridge } from '../lib/StyleBridge';

function renderTree(tree: RenderElement | null): JSX.Element | null {
  if (!tree) return null;
  return React.createElement(tree.element, tree.attributes, tree.children?.map(renderTree));
}

// deck.gl & friends are imported dynamically to prevent module-level version
// detection throws (deck.gl throws if it detects multiple versions at eval time,
// which kills the entire JS bundle before React can mount).
type DeckGLModules = {
  COORDINATE_SYSTEM: typeof import('@deck.gl/core').COORDINATE_SYSTEM;
  PointCloudLayer: typeof import('@deck.gl/layers').PointCloudLayer;
  GeoJsonLayer: typeof import('@deck.gl/layers').GeoJsonLayer;
  MapboxOverlay: typeof import('@deck.gl/mapbox').MapboxOverlay;
  LASLoader: typeof import('@loaders.gl/las').LASLoader;
  Matrix4: typeof import('@math.gl/core').Matrix4;
};
let _deckModules: DeckGLModules | null = null;
async function getDeckModules(): Promise<DeckGLModules> {
  if (_deckModules) return _deckModules;
  const [core, layers, mapbox, las, math] = await Promise.all([
    import('@deck.gl/core'),
    import('@deck.gl/layers'),
    import('@deck.gl/mapbox'),
    import('@loaders.gl/las'),
    import('@math.gl/core'),
  ]);
  _deckModules = {
    COORDINATE_SYSTEM: core.COORDINATE_SYSTEM,
    PointCloudLayer: layers.PointCloudLayer,
    GeoJsonLayer: layers.GeoJsonLayer,
    MapboxOverlay: mapbox.MapboxOverlay,
    LASLoader: las.LASLoader,
    Matrix4: math.Matrix4,
  };
  return _deckModules;
}

/**
 * NDVI from sand to deep green, the calm scale of the satellite map (src/services/ndvi_classes.py, NDVI_SHADES).
 * Returns [r, g, b, alpha] for a given NDVI value (0..1 range).
 */
function ndviColor(ndvi: number): [number, number, number, number] {
  const stops: [number, [number, number, number]][] = [
    [0.0, [232, 223, 200]], // #e8dfc8
    [0.25, [197, 199, 140]], // #c5c78c
    [0.5, [140, 168, 106]], // #8ca86a
    [0.75, [74, 127, 77]], // #4a7f4d
    [1.0, [44, 101, 64]], // #2c6540
  ];
  const clamped = Math.max(0, Math.min(1, ndvi));
  for (let i = 0; i < stops.length - 1; i++) {
    const [t0, c0] = stops[i];
    const [t1, c1] = stops[i + 1];
    if (clamped >= t0 && clamped <= t1) {
      const t = (clamped - t0) / (t1 - t0);
      return [
        Math.round(c0[0] + t * (c1[0] - c0[0])),
        Math.round(c0[1] + t * (c1[1] - c0[1])),
        Math.round(c0[2] + t * (c1[2] - c0[2])),
        220,
      ];
    }
  }
  return [232, 223, 200, 220];
}

/**
 * Create a deck.gl GeoJsonLayer with 3D extruded polygons for agri indices.
 * NDVI drives both fill colour (sand to green) and extrusion height.
 */
async function createAgriIndicesLayer(layerId: string, geojsonUrl: string) {
  const { GeoJsonLayer } = await getDeckModules();
  const response = await apiFetch(geojsonUrl);
  if (!response.ok) throw await serverError(response);
  const data = await response.json();

  // Compute min/max NDVI for normalisation
  let minNdvi = Infinity;
  let maxNdvi = -Infinity;
  for (const f of data.features ?? []) {
    const v = f.properties?.ndvi;
    if (typeof v === 'number') {
      if (v < minNdvi) minNdvi = v;
      if (v > maxNdvi) maxNdvi = v;
    }
  }
  if (!isFinite(minNdvi)) minNdvi = 0;
  if (!isFinite(maxNdvi)) maxNdvi = 1;
  const range = maxNdvi - minNdvi || 1;
  const maxHeight = 5000; // metres — visible at country zoom

  return new GeoJsonLayer({
    id: `deckgl-agri-${layerId}`,
    data,
    extruded: true,
    wireframe: true,
    opacity: 0.85,
    // a place without a figure is its outline only: flat, and without a colour of the scale
    getElevation: (f: any) => {
      const v = f.properties?.ndvi;
      return typeof v === 'number' ? ((v - minNdvi) / range) * maxHeight : 0;
    },
    getFillColor: (f: any) => {
      const v = f.properties?.ndvi;
      return typeof v === 'number' ? ndviColor((v - minNdvi) / range) : [0, 0, 0, 0];
    },
    getLineColor: [34, 34, 34, 200],
    getLineWidth: 80,
    lineWidthMinPixels: 1,
    pickable: true,
    autoHighlight: true,
    highlightColor: [255, 255, 255, 80],
  });
}

import { bbox } from '@turf/turf';
import { ArrowUp, Eye, EyeOff, History, Layers3, PanelRightOpen, SignalLow, Square, X } from 'lucide-react';
import { AJAXError, type LayerSpecification, type MapGeoJSONFeature, type MapOptions, Map as MLMap, NavigationControl } from 'maplibre-gl';
import type { ChatCompletionUserMessageParam } from 'openai/resources/chat/completions';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ReadyState } from 'react-use-websocket';
import { toast } from 'sonner';
import { AdminLevelsOverlay } from '@/components/AdminLevelsOverlay';
import { AskBar } from '@/components/AskBar';
import AttributeTable from '@/components/AttributeTable';
import { panelPadding } from '@/components/CardAnswer';
import { CloseLookBubbles } from '@/components/CloseLookBubbles';
import { DroneCards } from '@/components/DroneCards';
import { FeaturePanel } from '@/components/FeaturePanel';
import { SOURCE as FIELDS_SOURCE, FieldTaps, type FieldWork, type PickedLand } from '@/components/FieldTaps';
import { useFollowProjectIndustry } from '@/components/IndustryGate';
import { LandByParcel } from '@/components/LandByParcel';
import { LandInChat, landAsked } from '@/components/LandInChat';
import LayerList from '@/components/LayerList';
import {
  drawerPadding,
  keyOnMap,
  MapDrawer,
  MapDrawerProvider,
  OURS,
  stripCovers,
  ToolSlot,
  useCardGivesWay,
  useCardPlace,
  useMapAboveSheet,
  useMapDrawer,
  useRoomForKey,
} from '@/components/MapDrawer';
import { MapHeader } from '@/components/MapHeader';
import { MapLegends } from '@/components/MapLegends';
import { parcelName, parcelPlace } from '@/components/ParcelCard';
import { ParcelLines, parcelAt } from '@/components/ParcelLines';
import { ParcelMaps } from '@/components/ParcelMaps';
import { WIDE_PX } from '@/components/Rail';
import { TerrainOverlay } from '@/components/TerrainOverlay';
import { TowerCards } from '@/components/towers/TowerCards';
import { Input } from '@/components/ui/input';
import VersionVisualization from '@/components/VersionVisualization';
import { ANSWER_FILL } from '@/hooks/useAnswerPlots';
import { rememberAsked } from '@/hooks/useAskedQuestions';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { useKeptSwitch } from '@/hooks/useKeptSwitch';
import { useLandByParcel } from '@/hooks/useLandByParcel';
import { useLandDay } from '@/hooks/useLandDay';
import { useNoMaps } from '@/hooks/useLandMaps';
import { useOffline } from '@/hooks/useOffline';
import { useOneParcel } from '@/hooks/useOneParcel';
import { outlineFill, usePickedDot } from '@/hooks/useOutlines';
import { type OpenParcel, useParcelFromSage, useParcelsInView } from '@/hooks/useParcels';
import { useSpotFigures } from '@/hooks/useSpotFigures';
import { type Asked, asSent, boxSays } from '@/lib/askAbout';
import type { AskSage } from '@/lib/cardAnswer';
import { inspectionPhoto, inspectionPhotoUrl } from '@/lib/inspectionPhoto';
import { farmPhotos, landAbout, landBounds, landLayer, onlyPlaces, parcelLand, shortName } from '@/lib/landMaps';
import { LandPlacesProvider } from '@/lib/landPlaces';
import { MapButton, WHOLE } from '@/lib/mapButton';
import { addScale } from '@/lib/mapScale';
import { OPENING_MAX_ZOOM, openingBox, photoBoxes } from '@/lib/openingView';
import { type PendingQuestion, pendingText, questionsHeld } from '@/lib/sagePending';
import { landStarters, sageStarters } from '@/lib/sageStarters';
import { bringIntoSight, MOST_ZOOM } from '@/lib/showOutline';
import { light, photosUnder, tappedThing } from '@/lib/tappedFeature';
import { useIsMobile } from '../hooks/use-mobile';
import { createAnalyticsTurnId, track, trackDuration, trackError } from '../lib/analytics';
import { askAgainForCutTiles } from '../lib/cutTiles';
import { followTheGround } from '../lib/followTheGround';
import type { ErrorEntry, UploadingFile } from '../lib/frontend-types';
import { keepZoomLimit } from '../lib/keepZoomLimit';
import { type Hidden, hideInStyle, isHidden } from '../lib/layerVisibility';
import { isServerTileFailure, reportMapHealth, stopWatchingGraphics, watchGraphics } from '../lib/mapHealth';
import {
  isConnectionFailure,
  layerFailureMessage,
  NO_CONNECTION,
  noMapMessage,
  PART_NOT_LOADED,
  refusedWithoutWords,
  serverFailureMessage,
} from '../lib/mapLoadError';
import { fetchNextPictures } from '../lib/nextPictures';
import { nobodyAnswered, serverIsAway } from '../lib/serverAway';
import { serverError } from '../lib/serverError';
import type {
  AnswerCard,
  Conversation,
  EphemeralAction,
  MapData,
  MapLayer,
  MapProject,
  MapTreeResponse,
  MessageSendRequest,
  SanitizedMessage,
} from '../lib/types';
import type { MobileWorkspacePanel } from '../lib/workspacePanels';
import { toggleMobileWorkspacePanel } from '../lib/workspacePanels';
import { type SageLink, SageLive, SageReply, sageWorking } from './SageReply';

const EMPTY_POINT_CLOUD_LAYERS: MapLayer[] = [];

// SWAP_XY is created lazily via getDeckModules() since Matrix4 is dynamically imported.

const NO_LAYERS: MapLayer[] = [];
const CHATS_HIDDEN_KEY = 'ingabe.chatsHidden';
const PANELS_HIDDEN_KEY = 'ingabe.panelsHidden';
interface MapLibreMapProps {
  mapId: string;
  width?: string;
  height?: string;
  className?: string;
  project: MapProject;
  mapData?: MapData | null;
  mapTree: MapTreeResponse | null;
  conversationId: number | null;
  conversations: Conversation[];
  conversationsEnabled: boolean;
  setConversationId: (conversationId: number | null) => void;
  readyState: number;
  openDropzone?: () => void;
  addTakenPhotos: React.ComponentProps<typeof LayerList>['addTakenPhotos'];
  invalidateProjectData: () => void;
  uploadingFiles?: UploadingFile[];
  hiddenLayerIDs: string[];
  /** The hidden layers a person switched off, without those that are off only to keep the photo clear. */
  layersSwitchedOff: string[];
  toggleLayerVisibility: (layerId: string) => void;
  land: LandChoice;
  /** The question card Sage answered from last, a new one each time; and how one is asked for here. */
  cardAsked: AnswerCard | null;
  askCard: (card: AnswerCard | null) => void;
  mapRef: React.RefObject<MLMap | null>;
  replayEphemeralLayers?: () => void;
  activeActions: EphemeralAction[];
  setActiveActions: React.Dispatch<React.SetStateAction<EphemeralAction[]>>;
  streamingText?: string;
  addError: (message: string, shouldOverrideMessages?: boolean, sourceId?: string) => void;
  dismissError: (errorId: string) => void;
  errors: ErrorEntry[];
  invalidateMapData: () => void;
}

const H3_RENDER_LAYER_PREFIXES = ['h3-risk-fill-', 'h3-risk-extrusion-', 'h3-risk-outline-'];

function getH3RenderLayerIds(map: MLMap): string[] {
  const style = map.getStyle();
  const layers = style.layers ?? [];
  const h3LayerIds = layers
    .map((layer) => layer.id)
    .filter(
      (layerId): layerId is string =>
        H3_RENDER_LAYER_PREFIXES.some((prefix) => layerId.startsWith(prefix)) && Boolean(map.getLayer(layerId)),
    );
  return Array.from(new Set(h3LayerIds));
}

function trackH3RenderVerification(map: MLMap, projectId: string, mapId: string) {
  const h3LayerIds = getH3RenderLayerIds(map);
  if (h3LayerIds.length === 0) return;

  const sourceIds = new Set(
    h3LayerIds
      .map((layerId) => map.getLayer(layerId))
      .filter((layer): layer is NonNullable<ReturnType<MLMap['getLayer']>> => Boolean(layer))
      .map((layer) => ('source' in layer ? layer.source : null))
      .filter((sourceId): sourceId is string => typeof sourceId === 'string'),
  );
  const canvas = map.getCanvas();
  const viewport: [[number, number], [number, number]] = [
    [0, 0],
    [canvas.clientWidth, canvas.clientHeight],
  ];
  const features = map.queryRenderedFeatures(viewport, { layers: h3LayerIds });
  track('map_h3_render_verified', {
    project_id: projectId,
    map_id: mapId,
    h3_style_layer_count: h3LayerIds.length,
    h3_source_count: sourceIds.size,
    h3_rendered_feature_count: features.length,
    zoom: Number(map.getZoom().toFixed(2)),
    status: features.length > 0 ? 'visible' : 'empty',
  });
}

export default function MapLibreMap({
  mapId,
  width = '100%',
  height = '500px',
  className = '',
  project,
  mapData,
  mapTree,
  conversationId,
  conversations,
  conversationsEnabled,
  setConversationId,
  readyState,
  openDropzone,
  addTakenPhotos,
  uploadingFiles,
  hiddenLayerIDs,
  layersSwitchedOff,
  toggleLayerVisibility,
  land,
  cardAsked,
  askCard,
  mapRef,
  replayEphemeralLayers,
  activeActions,
  setActiveActions,
  streamingText,
  addError,
  dismissError,
  errors,
  invalidateProjectData,
  invalidateMapData,
}: MapLibreMapProps) {
  // Projects default to agriculture; farm-only wording and controls show only there (audit R1-28).
  const farmProject = (project.industry ?? 'agriculture') === 'agriculture';
  useFollowProjectIndustry(project.industry);
  const mapContainerRef = useRef<HTMLDivElement>(null);
  const localMapRef = useRef<MLMap | null>(null);
  const styleBridgeRef = useRef<StyleBridge | null>(null);
  const deckOverlayRef = useRef<any>(null);
  // Incremented each time the map is destroyed/recreated so dependent effects
  // (controls, basemap, click handler) re-attach to the new map instance.
  const [mapInstanceId, setMapInstanceId] = useState(0);
  // the reader is at work on the photo itself: outlining a field, or moving the line of one or of a plot Ingabe found
  const [fieldAtWork, setFieldAtWork] = useState<FieldWork>(null);
  const [movingPlot, setMovingPlot] = useState(false);
  const tappingField = fieldAtWork !== null || movingPlot;
  const tappingRef = useRef(tappingField);
  tappingRef.current = tappingField;
  // an answer to a question is shown on the photo: the outlines a person kept step off it
  const [answerOnPhoto, setAnswerOnPhoto] = useState(false);
  const [offerSlot, setOfferSlot] = useState<HTMLDivElement | null>(null);
  const [fieldInUse, setFieldInUse] = useState(false); // a field is being outlined, or one is picked
  // the land whose card is open in Fields, one of the reader's fields or a plot Ingabe found: the question box asks about it
  const [pickedField, setPickedField] = useState<PickedLand | null>(null);
  const [pickedPlot, setPickedPlot] = useState<PickedLand | null>(null);
  const picked = pickedField ?? pickedPlot;
  const [photoAsks, setPhotoAsks] = useState<AskSage[] | null>(null);
  const [noMap, setNoMap] = useState<string | null>(null); // why this browser shows no map at all
  const [place, setPlace] = useState<string[]>([]);
  const borders = useKeptSwitch('mundi.adminOutlines', true);
  const hills = useKeptSwitch('mundi.terrain3d', false);
  const parcelSwitch = useKeptSwitch('mundi.parcels', true);
  const [openParcel, setOpenParcel] = useState<OpenParcel | null>(null);
  const [toldMoreOf, setToldMoreOf] = useState<string | null>(null); // the parcel of which a phone shows more than its strip
  const [background, setBackground] = useState<string | null>(null); // chosen since the map was read
  // The one drawer beside the map (components/MapDrawer.tsx), when this device asked for it: the tools then live
  // in it and nothing is placed over the photo.
  const drawer = useMapDrawer();
  const closeDrawer = useRef(drawer.close);
  closeDrawer.current = drawer.close;
  /** On a phone the drawer's sheet would lie over the card of what was tapped. */
  const clearOfTheSheet = useCallback(() => {
    if (window.innerWidth < WIDE_PX) closeDrawer.current();
  }, []);
  const mayEdit = useMayEdit();
  const narrowScreen = useIsMobile();
  const { on: oneDrawer, open: openTool } = drawer;
  const onFieldInUse = useCallback(
    (inUse: boolean) => {
      setFieldInUse(inUse);
      if (inUse && oneDrawer) openTool('fields');
    },
    [oneDrawer, openTool],
  );
  const [layerSymbols, setLayerSymbols] = useState<{
    [layerId: string]: JSX.Element;
  }>({});
  const [loadingSourceIds, setLoadingSourceIds] = useState<Set<string>>(new Set());
  const [mobileWorkspacePanel, setMobileWorkspacePanel] = useState<MobileWorkspacePanel>(null);
  // Wide screens: the chats panel can be hidden so the map has the whole width; remembered on this device.
  const [chatsHidden, setChatsHiddenState] = useState(() => {
    try {
      return localStorage.getItem(CHATS_HIDDEN_KEY) === '1';
    } catch {
      return false;
    }
  });
  const setChatsHidden = (hidden: boolean) => {
    setChatsHiddenState(hidden);
    try {
      localStorage.setItem(CHATS_HIDDEN_KEY, hidden ? '1' : '0');
    } catch {
      // private window or blocked storage: the choice lasts for this visit only
    }
  };
  // The panels over the map (layers, cards, legends, the Sage box) can be put away so the photo is seen whole;
  // remembered on this device. They also step aside by themselves while a field is being outlined.
  const [panelsHidden, setPanelsHiddenState] = useState(() => {
    try {
      return localStorage.getItem(PANELS_HIDDEN_KEY) === '1';
    } catch {
      return false;
    }
  });
  const setPanelsHidden = (hidden: boolean) => {
    setPanelsHiddenState(hidden);
    try {
      localStorage.setItem(PANELS_HIDDEN_KEY, hidden ? '1' : '0');
    } catch {
      // private window or blocked storage: the choice lasts for this visit only
    }
  };
  const mapClear = !oneDrawer && (panelsHidden || tappingField);
  // With the one drawer the tools are beside the map, but what is drawn ON the map for reading (legends, close-look
  // bubbles, the place names) still steps aside while a field is being outlined, as before: a tap must reach the photo.
  const mapQuiet = mapClear || (oneDrawer && tappingField);
  const [isMapReady, setIsMapReady] = useState(false);
  // The drawer opens and closes beside the map, so the map's box changes width with no window resize: the map
  // is told, or it would keep drawing at its old size.
  // biome-ignore lint/correctness/useExhaustiveDependencies: a new map instance must be watched again
  useEffect(() => {
    const box = mapContainerRef.current;
    if (!oneDrawer || !box) return;
    const watcher = new ResizeObserver(() => mapRef.current?.resize());
    watcher.observe(box);
    return () => watcher.disconnect();
  }, [oneDrawer, mapInstanceId]);

  const {
    overrides: paintOverrides,
    overridesRef: paintOverridesRef,
    setLayerOpacity,
    setLayerColor,
  } = useLayerPaintOverrides({
    map: localMapRef.current,
    mapId,
    isMapReady,
  });

  const { data: basemapsData } = useQuery({
    queryKey: ['basemaps', 'available'],
    queryFn: async () => {
      const response = await apiFetch('/api/basemaps/available');
      if (!response.ok) throw await serverError(response);
      return (await response.json()) as { styles: string[]; display_names?: Record<string, string> };
    },
  });
  const availableBasemaps = basemapsData?.styles ?? [];
  const basemapDisplayNames = basemapsData?.display_names ?? {};

  // Track per-source loading state: listeners are attached after map load

  const loadingLayerIDs = useMemo(() => {
    if (!mapData?.layers) return [] as string[];
    return mapData.layers.map((l) => l.id).filter((id) => loadingSourceIds.has(id));
  }, [mapData?.layers, loadingSourceIds]);

  const pointCloudLayers = useMemo(() => {
    const filtered = mapData?.layers?.filter((layer) => layer.type === 'point_cloud') ?? EMPTY_POINT_CLOUD_LAYERS;
    return filtered.length === 0 ? EMPTY_POINT_CLOUD_LAYERS : filtered;
  }, [mapData?.layers]);

  // Layers flagged for deck.gl 3D extrusion (agri indices choropleth)
  const deckgl3dLayers = useMemo(() => {
    return mapData?.layers?.filter((layer) => (layer.metadata as any)?.deckgl_3d === true) ?? [];
  }, [mapData?.layers]);

  const createPointCloudLayer = useCallback(async (pclayer: MapLayer) => {
    const { COORDINATE_SYSTEM, PointCloudLayer, LASLoader, Matrix4 } = await getDeckModules();
    const SWAP_XY = new Matrix4().set(0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1);

    // some projection-foo to compensate for web mercator (gross!) and
    // latitude-longitude disagreements (SWAP_XY)
    const { lon, lat } = pclayer.metadata?.pointcloud_anchor as { lon: number; lat: number };
    if (!lon || !lat) {
      console.error('no anchor', pclayer);
      return;
    }
    const R = 6378137;
    const d2r = Math.PI / 180;
    const cosA = Math.cos(lat * d2r);

    const mPerDegLon = R * d2r * cosA;
    const mPerDegLat = R * d2r;
    const translate = new Matrix4().translate([-lon, -lat, 0]);
    const scale = new Matrix4().scale([mPerDegLon, mPerDegLat, 1]);
    const modelMatrix = scale.multiplyRight(translate).multiplyRight(SWAP_XY);

    const layer = new PointCloudLayer({
      id: `point-cloud-layer-${pclayer.id}`,
      data: `/api/layer/${pclayer.id}.laz`,
      loaders: [LASLoader],
      loadOptions: {
        las: {
          fp64: true,
        },
      },
      modelMatrix: modelMatrix,
      coordinateSystem: COORDINATE_SYSTEM.METER_OFFSETS,
      coordinateOrigin: [lon, lat, 0],
      getColor: (_d, dinfo) => {
        const mesh = (dinfo.data as any).loaderData;

        if (!mesh.maxs || !mesh.mins) {
          return [100, 100, 255, 255];
        }

        // TODO: improve this. its a fast percentile approximation
        // but life can always be better. pastures are greener
        const pointData = dinfo.data as any;
        const currentZ = pointData.attributes.POSITION.value[dinfo.index * 3 + 2];

        if (!mesh.percentileCache) {
          const numPoints = pointData.attributes.POSITION.value.length / 3;
          const sampleSize = Math.min(5000, numPoints);
          const zValues = [];

          for (let i = 0; i < sampleSize; i++) {
            const idx = Math.floor((i / sampleSize) * numPoints) * 3 + 2;
            zValues.push(pointData.attributes.POSITION.value[idx]);
          }

          zValues.sort((a, b) => a - b);
          mesh.percentileCache = {
            p5: zValues[Math.floor(sampleSize * 0.05)],
            p95: zValues[Math.floor(sampleSize * 0.95)],
          };
        }

        const { p5, p95 } = mesh.percentileCache;
        const range = p95 - p5;

        if (range === 0) {
          return [100, 100, 255, 255];
        }

        const clampedZ = Math.max(p5, Math.min(p95, currentZ));
        const normalizedZ = (clampedZ - p5) / range;

        // TODO: interpolate between two pretty colors
        const r = Math.round(normalizedZ * 255);
        const g = Math.round(normalizedZ * 255);
        const b = Math.round((1 - normalizedZ) * 255);
        return [r, g, b, 255];
      },
      pointSize: 1,
      onError: (error: any) => {
        console.error('Point cloud loading error: ' + error.message);
      },
    });
    return layer;
  }, []);

  const [showAttributeTable, setShowAttributeTable] = useState(false);
  const [selectedLayer, setSelectedLayer] = useState<MapLayer | null>(null);

  const [isCancelling, setIsCancelling] = useState(false);

  // Function to handle basemap changes — merges the new basemap into the
  // current style and applies it with a single setStyle() call.
  // This is more robust than imperatively adding/removing layers because
  // setStyle() handles all the internal bookkeeping atomically.
  // biome-ignore lint/correctness/useExhaustiveDependencies: paint overrides are read from a mutable ref at action time.
  const handleBasemapChange = useCallback(async (newBasemap: string) => {
    const map = localMapRef.current;
    if (!map) return;

    try {
      // 1. Fetch the new basemap style from the lightweight endpoint
      const response = await apiFetch(`/api/basemaps/${newBasemap}/style.json`);
      if (!response.ok) throw await serverError(response);
      const newBasemapStyle = await response.json();

      // 2. The farm's own layers on the new background, with paint overrides so they survive the setStyle diff
      const currentStyle = map.getStyle();
      if (!currentStyle) return;
      const mergedStyle = onBackground(currentStyle, newBasemapStyle, newBasemap);
      injectOverridesIntoStyle(mergedStyle, paintOverridesRef.current);
      hideInStyle(mergedStyle, hiddenLayerIDsRef.current);

      // Preserve projection
      const currentProjection = map.getProjection();

      // 3. Apply with setStyle — MapLibre diffs and updates atomically
      changeStyle(map, mergedStyle);

      // Re-apply non-mercator projection
      if (currentProjection?.type && currentProjection.type !== 'mercator') {
        map.once('style.load', () => {
          map.setProjection(currentProjection);
        });
      }

      // 4. This person's choice, on this device: the map itself, which others open too, is not changed
      keepBackground(newBasemap);
      setBackground(newBasemap);
    } catch (error) {
      console.error('Error switching basemap:', error);
      toast.error("Couldn't change the background. Try again.");
    }
  }, []);

  // State for changelog entries
  // State for changelog entries from map data
  const [__changelog, setChangelog] = useState<
    Array<{
      summary: string;
      timestamp: string;
      mapState: string;
    }>
  >([]);

  // Process changelog data when mapData changes
  useEffect(() => {
    if (mapData?.changelog) {
      const formattedChangelog = mapData.changelog.map((entry) => ({
        summary: entry.message,
        timestamp: entry.last_edited
          ? new Date(entry.last_edited).toLocaleTimeString([], {
              hour: '2-digit',
              minute: '2-digit',
            })
          : 'Unknown time',
        mapState: entry.map_state,
      }));
      setChangelog(formattedChangelog);
    }
  }, [mapData]);

  const queryClient = useQueryClient();
  useEffect(() => {
    if (isCancelling) {
      const cancelActions = async () => {
        try {
          const res = await apiFetch(`/api/maps/${mapId}/messages/cancel`, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
            },
            // this chat only: someone else may be asking on this map at the same moment
            body: JSON.stringify({ conversation_id: conversationId }),
          });
          if (!res.ok) throw await serverError(res);
          const body = (await res.json().catch(() => ({}))) as { closed?: boolean };
          // A turn that was no longer running is closed by the server: read the conversation again so the
          // "working…" panel gives way to the closing message.
          if (body.closed) await queryClient.invalidateQueries({ predicate: (q) => q.queryKey[4] === 'tree' });
          toast.success('Sage stopped');
        } catch {
          toast.error('Could not stop Sage. Try again.');
        } finally {
          setIsCancelling(false);
        }
      };

      cancelActions();
    }
  }, [isCancelling, mapId, conversationId, queryClient]);

  const [selectedFeature, setSelectedFeature] = useState<MapGeoJSONFeature | null>(null);
  const [tappedAt, setTappedAt] = useState<[number, number] | null>(null); // where its thing was tapped
  const [tappedPhotos, setTappedPhotos] = useState<MapGeoJSONFeature[]>([]); // the photos under that tap, it among them
  const [tappedOn, setTappedOn] = useState<OpenParcel | null>(null); // and the registered parcel it lies on
  const landAt = picked?.at ?? openParcel?.parcel.properties.at ?? null;
  const itsCard = selectedFeature ? `tapped at ${tappedAt}` : (openParcel?.parcel.properties.upi ?? null);
  const parcelMore = openParcel !== null && toldMoreOf === openParcel.parcel.properties.upi;
  const overMap = drawer.active ?? (itsCard === null ? null : selectedFeature || stripCovers(parcelMore) !== 'strip' ? 'card' : 'strip');
  useMapAboveSheet(mapRef, overMap, selectedFeature ? tappedAt : landAt);
  usePickedDot(mapRef.current, selectedFeature);
  useSpotFigures(mapRef.current, drawer.active !== 'fields' && !tappingField);
  useCardPlace('fields', picked?.name ?? openParcel?.parcel.properties.upi ?? null, drawer);

  const selectFeature = useCallback(
    (feat: MapGeoJSONFeature | null) => {
      if (!mapRef.current) return;
      const newMap = mapRef.current;

      setSelectedFeature((prev: MapGeoJSONFeature | null) => {
        if (prev) {
          // The style may be on its way to another one (e.g. layer deleted → child map navigation).
          // Guard so a stale prev doesn't block selecting the new feature.
          try {
            light(newMap, prev, false);
          } catch (_) {
            // no style now — nothing to deselect
          }
        }

        if (feat) light(newMap, feat, true);

        return feat;
      });
    },
    [mapRef],
  );
  const zoomToLand = useCallback(
    (land: GeoJSON.Geometry | undefined) => {
      if (!land || !mapRef.current) return;
      const [west, south, east, north] = bbox(land);
      mapRef.current.fitBounds(
        [
          [west, south],
          [east, north],
        ],
        { padding: drawerPadding(true) ?? 50, maxZoom: MOST_ZOOM, duration: 1000 }, // beside its card, not under it
        OURS,
      );
    },
    [mapRef],
  );
  const itsLayer = selectedFeature?.source;
  useCardGivesWay(
    useCallback(() => selectFeature(null), [selectFeature]),
    {
      tool: drawer.active,
      land: picked?.name ?? openParcel?.parcel.properties.upi ?? null, // one thing is open at a time, and a question is about it
      drawing: tappingField,
      gone: Boolean(itsLayer && mapData && (hiddenLayerIDs.includes(itsLayer) || !mapData.layers?.some((l) => l.id === itsLayer))),
    },
  );

  const inFields = drawer.active === 'fields';
  const closeParcel = useCallback(() => {
    setOpenParcel(null);
    setToldMoreOf(null);
  }, []);
  useCardGivesWay(closeParcel, { tool: inFields ? null : drawer.active, land: picked?.name ?? null, drawing: tappingField, gone: false });
  const onOpenParcel = useCallback(
    (parcel: OpenParcel | null) => {
      setOpenParcel(parcel);
      setToldMoreOf(null);
      if (parcel && !inFields) clearOfTheSheet();
    },
    [inFields, clearOfTheSheet],
  );

  useParcelFromSage(activeActions, setOpenParcel);
  const { waiting: nothingElse } = land;
  const opened = openParcel?.parcel.properties.upi;
  useOneParcel(opened ?? null, closeParcel, land, mapData?.layers ?? NO_LAYERS);
  useEffect(() => {
    if (opened) nothingElse(); // another parcel was opened: a map that was still being made for the one before is not turned to
  }, [opened, nothingElse]);

  const UPDATE_KUE_POINTER_MSEC = 40;
  const KUE_CURVE_DURATION_MS = 2000;

  // State for Kue's animated positions (indexed by action_id)
  const [kuePositions, setKuePositions] = useState<Record<string, { lng: number; lat: number }>>({});
  const [kueTargetPoints, setKueTargetPoints] = useState<Record<string, Array<{ lng: number; lat: number }>>>({});

  // Generate random points within layer bounds
  const generateRandomPointsInBounds = useCallback((bounds: number[], count: number = 3) => {
    const [minLng, minLat, maxLng, maxLat] = bounds;
    const points = [];

    for (let i = 0; i < count; i++) {
      points.push({
        lng: minLng + Math.random() * (maxLng - minLng),
        lat: minLat + Math.random() * (maxLat - minLat),
      });
    }

    return points;
  }, []);

  // Quadratic Bezier curve interpolation from p0 to p2 through p1
  const bezierInterpolate = useCallback(
    (p0: { lng: number; lat: number }, p1: { lng: number; lat: number }, p2: { lng: number; lat: number }, t: number) => {
      const invT = 1 - t;
      return {
        lng: invT * invT * p0.lng + 2 * invT * t * p1.lng + t * t * p2.lng,
        lat: invT * invT * p0.lat + 2 * invT * t * p1.lat + t * t * p2.lat,
      };
    },
    [],
  );

  // Update Kue's target points when active actions change
  useEffect(() => {
    const activeLayerActions = activeActions.filter((action) => action.status === 'active' && action.layer_id);

    // Get current action IDs
    const currentActionIds = new Set(activeLayerActions.map((action) => action.action_id));

    // Remove state for actions that are no longer active
    setKuePositions((prev) => {
      const filtered = Object.fromEntries(Object.entries(prev).filter(([actionId]) => currentActionIds.has(actionId)));
      return filtered;
    });
    setKueTargetPoints((prev) => {
      const filtered = Object.fromEntries(Object.entries(prev).filter(([actionId]) => currentActionIds.has(actionId)));
      return filtered;
    });

    // Add state for new actions
    if (mapData?.layers) {
      activeLayerActions.forEach((action) => {
        const layer = mapData.layers.find((l) => l.id === action.layer_id);
        if (layer?.bounds && layer.bounds.length >= 4) {
          const actionId = action.action_id;

          // Only initialize if not already present
          setKueTargetPoints((prev) => {
            if (prev[actionId]) return prev;
            const newTargetPoints = generateRandomPointsInBounds(layer.bounds!);
            return { ...prev, [actionId]: newTargetPoints };
          });

          setKuePositions((prev) => {
            if (prev[actionId]) return prev;
            const newTargetPoints = generateRandomPointsInBounds(layer.bounds!);
            return { ...prev, [actionId]: newTargetPoints[0] };
          });
        }
      });
    }
  }, [activeActions, mapData, generateRandomPointsInBounds]);

  // Animate Kue's positions based on timestamp
  useEffect(() => {
    const activeActionIds = Object.keys(kueTargetPoints);
    if (activeActionIds.length === 0) return;

    const interval = setInterval(() => {
      const now = Date.now();

      activeActionIds.forEach((actionId) => {
        const targetPoints = kueTargetPoints[actionId];

        if (targetPoints && targetPoints.length >= 2) {
          // Calculate progress based on timestamp modulo curve duration
          const progress = (now % KUE_CURVE_DURATION_MS) / KUE_CURVE_DURATION_MS;

          // Check if we've started a new curve cycle
          const currentCycle = Math.floor(now / KUE_CURVE_DURATION_MS);
          const lastCycle = Math.floor((now - UPDATE_KUE_POINTER_MSEC) / KUE_CURVE_DURATION_MS);

          if (currentCycle !== lastCycle) {
            // Generate new random points for the new curve
            const layer = mapData?.layers?.find((l) => activeActions.find((a) => a.action_id === actionId)?.layer_id === l.id);
            if (layer?.bounds) {
              const newTargetPoints = generateRandomPointsInBounds(layer.bounds);
              setKueTargetPoints((prev) => ({
                ...prev,
                [actionId]: newTargetPoints,
              }));
              return; // Skip position update this frame to use new points next frame
            }
          }

          const startPoint = targetPoints[0];
          const middlePoint = targetPoints[1];
          const endPoint = targetPoints[2];

          const interpolatedPosition = bezierInterpolate(startPoint, middlePoint, endPoint, progress);

          setKuePositions((prev) => ({
            ...prev,
            [actionId]: interpolatedPosition,
          }));
        }
      });
    }, UPDATE_KUE_POINTER_MSEC);

    return () => clearInterval(interval);
  }, [kueTargetPoints, activeActions, mapData, bezierInterpolate, generateRandomPointsInBounds]);

  // Generate GeoJSON from pointer positions
  const pointsGeoJSON = useMemo(() => {
    const features: GeoJSON.Feature[] = [];

    // Add Kue's animated positions
    Object.entries(kuePositions).forEach(([actionId, position]) => {
      features.push({
        type: 'Feature' as const,
        geometry: {
          type: 'Point' as const,
          coordinates: [position.lng, position.lat],
        },
        properties: { user: 'Sage', abbrev: 'Sage', color: '#ff69b4', actionId },
      });
    });

    return {
      type: 'FeatureCollection' as const,
      features,
    };
  }, [kuePositions]);

  const loadLegendSymbols = useCallback(
    (map: MLMap) => {
      const style = map.getStyle();

      // Check if style and style.layers exist before proceeding
      if (!style || !style.layers) return;

      mapData?.layers?.forEach((layer) => {
        const layerId = layer.id;

        const mapLayer = style.layers.find((styleLayer) => 'source' in styleLayer && (styleLayer as any).source === layerId);

        if (mapLayer) {
          const tree: RenderElement | null = legendSymbol({
            sprite: style.sprite,
            zoom: map.getZoom(),
            layer: mapLayer as any,
          });
          // long lasting bug
          if (tree?.attributes?.style?.backgroundImage === 'url(null)') {
            tree.attributes.style.backgroundImage = 'none';
            tree.attributes.style.width = '16px';
            tree.attributes.style.height = '16px';
            tree.attributes.style.opacity = '1.0';
          }

          const symbolElement = renderTree(tree);
          if (symbolElement) {
            setLayerSymbols((prev) => ({
              ...prev,
              [layerId]: symbolElement as JSX.Element,
            }));
          }
        }
      });
    },
    [mapData],
  );

  // effect runs when map initializes AND when new point clouds are added
  // biome-ignore lint/correctness/useExhaustiveDependencies: container recreation is driven by map and point-cloud lifecycle; style updates run elsewhere.
  useEffect(() => {
    if (!mapContainerRef.current) return;
    const mapInitStartedAt = Date.now();

    // need to nuke in order to re-draw, TODO this can be improved
    if (localMapRef.current) {
      stopWatchingGraphics(localMapRef.current.getCanvas());
      localMapRef.current.remove();
      localMapRef.current = null;
    }
    if (mapRef.current) {
      (mapRef as any).current = null;
    }

    try {
      // Initialize the map with a basic style first
      const mapOptions: MapOptions = {
        container: mapContainerRef.current,
        style: {
          version: 8,
          sources: {},
          layers: [],
        }, // Start with empty style so map loads
        attributionControl: {
          compact: false,
        },
        maxZoom: 24, // MapLibre stops at 22; a 3 mm drone map shows single seedlings two steps further in
        locale: { 'NavigationControl.ResetBearing': 'North up' }, // it read "Drag to rotate map, click to reset north"
      };

      const newMap = new MLMap(mapOptions);
      keepZoomLimit(newMap);
      followTheGround(newMap);
      fetchNextPictures(newMap);
      setNoMap(null);
      localMapRef.current = newMap;
      watchGraphics(newMap.getCanvas());
      if (mapRef.current !== undefined) {
        (mapRef as any).current = newMap;
      }

      // Add navigation controls immediately — they're pure-DOM controls
      // that don't need the style to be loaded.
      newMap.addControl(new NavigationControl(), 'top-right');
      addScale(newMap);

      // Signal dependent effects (controls, basemap, click handler) to re-attach
      setMapInstanceId((id) => id + 1);

      // Define cursor image loading function
      const loadCursorImage = () => {
        const cursorImage = new Image();
        cursorImage.onload = () => {
          if (newMap.isStyleLoaded()) {
            if (newMap.hasImage('remote-cursor')) {
              newMap.removeImage('remote-cursor');
            }
            newMap.addImage('remote-cursor', cursorImage);
          }
        };
        cursorImage.src =
          'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAADIAAAAyCAYAAAAeP4ixAAAACXBIWXMAAAsTAAALEwEAmpwYAAAAAXNSR0IArs4c6QAAAARnQU1BAACxjwv8YQUAAAIRSERBVHgB7dnNsdowFAXgQ5INO9OBt9m5BKUDOsAl0AHuIO4AUgF0YKgAOrCpwLDL7kbnPUHAETEY8yy98TejsWf8fnQsc3UBoNfr9WrkZoTwnMxmM8EnCCP0GcLIyXw+P4WJ4CG5tFwuZTQalfAwjFRtt1sJgoCrM4FHxCbPcwnDkGGm8ITcchFmBg/I//gURur4EkbuUZalRFHEMD/hKLkXw4zHY4aZw0HyqMlkwjBbPQI4RJowLQ3DhHCENOVafybPcCmMPMuVMNIGFzpnaUvXnbO0qcvOWdrWVecsr9BFfyav0iTMAM3xf+JZh8PhPIqieDvu93vsdjusVqu75/gNH2iz2SBN0/OEzTjoS6dRmOPeHHf4APIodsH8PT0U3jfB1prHL3gR3nXzaJzp8oo4jnmq8Pfud672xcpRlWUZV4SbnzOtvDXExcYW65Fx4lVKqdN1J1hDmFZjbH4m5qRvrEoGR1xNbrFY2PolPj4lA95YFQUHXIXA7Q42mU6nTq/K24SSJKl7TxFwpVh6q8zurdCCr2guGQwG0EEKff4D7+XU5rf2fTgcRvpxurpwPB6xXq9DffoLHXrkGyvFSlbFVTIV7p6/4QxrKTaPZgqPKFsp5qqYaufUZ111StuqsKrpawk8Yi3FbGngWNtS559SzBUym2MOz6R8gfNjIBOAm2IMD3H3591nAIVez21/ACUSSP4DF2G8AAAAAElFTkSuQmCC';
      };

      newMap.on('load', () => {
        reportMapHealth('map_load');
        setIsMapReady(true);
        trackDuration('map_renderer_initialized', mapInitStartedAt, {
          project_id: project.id,
          map_id: mapId,
          layer_count: mapData?.layers?.length ?? 0,
          point_cloud_layer_count: pointCloudLayers.length,
          deckgl_3d_layer_count: deckgl3dLayers.length,
        });
        // deck.gl overlay — dynamically imported and isolated so it can't prevent other setup
        (async () => {
          try {
            const { MapboxOverlay } = await getDeckModules();

            // Point cloud layers
            const overlaidPCLayers = await Promise.all(pointCloudLayers.map((layer) => createPointCloudLayer(layer)));

            // 3D extruded agri indices layers
            const overlaidAgriLayers = await Promise.all(
              deckgl3dLayers.map((layer) =>
                createAgriIndicesLayer(layer.id, `/api/layer/${layer.id}.geojson`).catch((err) => {
                  console.error(`Error creating agri 3D layer for ${layer.id}:`, err);
                  return null;
                }),
              ),
            );

            const allDeckLayers = [...overlaidPCLayers, ...overlaidAgriLayers].filter(Boolean);
            const deckOverlay = new MapboxOverlay({
              interleaved: true,
              layers: allDeckLayers,
            });
            deckOverlayRef.current = deckOverlay;
            newMap.addControl(deckOverlay);
            if (allDeckLayers.length) reportMapHealth('deck_ready');
          } catch (deckErr) {
            console.error('Error initializing deck.gl overlay:', deckErr);
            reportMapHealth('deck_error');
            trackError('map_deck_overlay_failed', deckErr, {
              project_id: project.id,
              map_id: mapId,
              point_cloud_layer_count: pointCloudLayers.length,
              deckgl_3d_layer_count: deckgl3dLayers.length,
            });
          }
        })();

        // Load cursor image initially
        loadCursorImage();

        // Attach source data loading listeners
        const clearLoading = (id: string) => {
          setLoadingSourceIds((prev) => {
            if (!prev.has(id)) return prev;
            const next = new Set(prev);
            next.delete(id);
            return next;
          });
        };
        const addLoading = (id: string) => {
          setLoadingSourceIds((prev) => {
            if (prev.has(id)) return prev;
            const next = new Set(prev);
            next.add(id);
            return next;
          });
        };

        const onSourceDataLoading = (e: any) => {
          const id = (e && (e.sourceId || (e.source && e.source.id))) as string | undefined;
          if (id) addLoading(id);
        };
        const onSourceData = (e: any) => {
          const id = (e && (e.sourceId || (e.source && e.source.id))) as string | undefined;
          if (!id) return;
          if (e?.sourceDataType === 'idle' || e?.isSourceLoaded === true) {
            clearLoading(id);
          }
        };
        const onStyleData = () => setLoadingSourceIds(new Set());

        newMap.on('sourcedataloading', onSourceDataLoading);
        newMap.on('sourcedata', onSourceData);
        newMap.on('styledata', onStyleData);
      });

      const askedAgain = askAgainForCutTiles(newMap);
      newMap.on('error', (e) => {
        // Ignore errors from the pointer-positions source — the remote-cursor
        // image is loaded asynchronously after map.on('load') and MapLibre
        // briefly complains about the missing sprite entry before it's added.
        if ((e as any).sourceId === 'pointer-positions') return;

        // Suppress spurious worker errors from maplibre-gl's blob worker.
        // In dev mode the message is "__publicField is not defined" (full esbuild helper name);
        // in production builds the variable is minified to 1-3 chars (e.g. "de is not defined").
        // Also suppress deck.gl multi-version warnings surfaced as map error events.
        if (e.error?.message && /^(__\w+|[\w$]{1,3}) is not defined$/.test(e.error.message)) return;
        if (e.error?.message?.includes('multiple versions detected')) return;
        if (askedAgain(e)) return; // not yet an error: it comes back as one if the new copy is no better
        if (!(e.error instanceof AJAXError)) reportMapHealth('map_error');
        else if (isServerTileFailure(e.error.status)) reportMapHealth('tile_error');

        // No answer at all is the connection, not the map: one quiet line, however many tiles fail, taken away
        // when the map loads again. (Each tile's message holds its own address, so they were never "the same
        // error" and a weak connection covered the screen with one card per tile.)
        const lostId = (e as any).sourceId;
        // a server that is away is the same; a background map's own server (Esri, OSM) is not ours to wait for
        const away = e.error instanceof AJAXError && nobodyAnswered(e.error.status, e.error.body?.type) && !BASEMAP_SOURCE_IDS.has(lostId);
        if (away || isConnectionFailure(e.error instanceof AJAXError ? e.error.status : undefined, e.error?.message)) {
          if (typeof lostId === 'string') lostSourcesRef.current.add(lostId);
          addError(NO_CONNECTION, true);
          watchForConnectionRef.current();
          return;
        }

        if (e.error instanceof AJAXError) {
          // 401 on tile requests = the sign-in session ended (tile requests carry
          // the session cookie). Say so instead of a confusing "Token expired".
          if (e.error.status === 401) {
            trackError('map_tile_auth_refresh_failed', e.error, {
              project_id: project.id,
              map_id: mapId,
              http_status: e.error.status,
            });
            addError(refusedWithoutWords(401), true);
            return;
          }
          // Non-auth 4xx errors: show the user the message
          if (e.error.status >= 400 && e.error.status < 500 && e.error.body instanceof Blob) {
            trackError('map_renderer_http_error', e.error, {
              project_id: project.id,
              map_id: mapId,
              source_id: 'sourceId' in e && typeof e.sourceId === 'string' ? e.sourceId : null,
              http_status: e.error.status,
            });
            // the server's own words for a reader; anything else (a gateway's page, a list of faults) is not for one
            (async () => {
              let detail: unknown;
              try {
                detail = JSON.parse(await e.error.body.text()).detail;
              } catch (why) {
                console.warn('A refused map request gave no words', why);
              }
              addError(typeof detail === 'string' ? detail : serverFailureMessage(e.error.status), true);
            })();
          } else if (e.error.status == 502 && e.error.message.indexOf('.mvt') !== -1) {
            // This just means database is slow
            const sourceId = 'sourceId' in e && typeof e.sourceId === 'string' ? e.sourceId : undefined;
            trackError('map_vector_tile_timeout', e.error, {
              project_id: project.id,
              map_id: mapId,
              source_id: sourceId,
              http_status: e.error.status,
            });
            addError(layerFailureMessage(502), true, sourceId);
          } else if (e.error.status == 422 && e.error.message.indexOf('.mvt') !== -1) {
            // Layer query is structurally incompatible with vector tile rendering
            // (e.g. non-integer id column, invalid geometry). Actionable by the user.
            const sourceId = 'sourceId' in e && typeof e.sourceId === 'string' ? e.sourceId : undefined;
            trackError('map_vector_tile_invalid_query', e.error, {
              project_id: project.id,
              map_id: mapId,
              source_id: sourceId,
              http_status: e.error.status,
            });
            addError(layerFailureMessage(422), true, sourceId);
          } else if (e.error.status == 500 && e.error.message.indexOf('.mvt') !== -1) {
            // Potentially an error with the query
            const sourceId = 'sourceId' in e && typeof e.sourceId === 'string' ? e.sourceId : undefined;
            trackError('map_vector_tile_query_failed', e.error, {
              project_id: project.id,
              map_id: mapId,
              source_id: sourceId,
              http_status: e.error.status,
            });
            addError(layerFailureMessage(500), true, sourceId);
          } else {
            // Unknown type of error?
            trackError('map_renderer_error', e.error, {
              project_id: project.id,
              map_id: mapId,
              http_status: e.error.status,
            });
            // a background map's tile (Esri, OSM): a gap in someone else's map is not ours to report
            const sourceId = 'sourceId' in e && typeof e.sourceId === 'string' ? e.sourceId : undefined;
            if (sourceId && BASEMAP_SOURCE_IDS.has(sourceId)) return;
            addError(serverFailureMessage(e.error.status), true, sourceId);
          }
        } else {
          // Non-AJAXError path: MapLibre often emits plain Error for tile requests.
          const sourceId = 'sourceId' in e && typeof e.sourceId === 'string' ? e.sourceId : undefined;
          // Suppress basemap tile errors (cloud gaps, network timeouts,
          // rate limiting from external tile providers like Esri, OSM, etc.)
          if (sourceId && BASEMAP_SOURCE_IDS.has(sourceId)) return;
          const msg = (e as any)?.error?.message as string | undefined;
          if (typeof msg === 'string') {
            const match = msg.match(/Bad response code:\s*(\d+)/);
            const code = match ? parseInt(match[1], 10) : null;
            if (code === 423) {
              track('map_tile_generation_pending', {
                project_id: project.id,
                map_id: mapId,
                source_id: sourceId,
                http_status: code,
              });
              addError('This layer is still being prepared. It takes 2 to 3 minutes: refresh the page then.', true, sourceId);
              return;
            }
            if (code === 403) {
              // 403 from tile requests = expired presigned S3 URL (PMTiles) or
              // external provider rate limiting. Trigger a style refresh to get
              // fresh presigned URLs, debounced to once per 30 seconds.
              console.warn('Tile source returned 403 (presigned URL may have expired)', sourceId);
              track('map_tile_presigned_url_expired', {
                project_id: project.id,
                map_id: mapId,
                source_id: sourceId,
                http_status: code,
              });
              if (styleUpdateCounterRef.current !== undefined) {
                const now = Date.now();
                if (!lastPresignedRefreshRef.current || now - lastPresignedRefreshRef.current > 30_000) {
                  lastPresignedRefreshRef.current = now;
                  styleUpdateCounterRef.current += 1;
                  // Force TanStack Query to refetch by updating the counter
                  setPresignedRefreshTrigger((prev) => prev + 1);
                  console.info('Triggering style.json refetch for fresh presigned URLs');
                }
              }
              return;
            }
            if (code === 502) {
              // 502 for tile/pmtiles requests means the file isn't in storage yet —
              // not actionable by the user, so log quietly instead of toasting.
              console.warn('Tile source returned 502 (file may be missing from storage)', sourceId);
              track('map_tile_storage_pending', {
                project_id: project.id,
                map_id: mapId,
                source_id: sourceId,
                http_status: code,
              });
              return;
            }
          }
          trackError('map_renderer_error', e.error, {
            project_id: project.id,
            map_id: mapId,
            source_id: sourceId,
          });
          console.error('Map error:', msg, sourceId);
          addError(PART_NOT_LOADED, true, sourceId);
        }
      });

      newMap.on('style.load', () => {
        loadCursorImage();
      });

      // Clean up on unmount
      return () => {
        setIsMapReady(false);
        stopWatchingGraphics(newMap.getCanvas());
        newMap.remove();
        localMapRef.current = null;
        if (mapRef.current !== undefined) {
          (mapRef as any).current = null;
        }
      };
    } catch (err) {
      console.error('Error initializing map:', err);
      trackError('map_renderer_init_failed', err, {
        project_id: project.id,
        map_id: mapId,
      });
      setNoMap(noMapMessage(err instanceof Error ? err.message : String(err)));
    }
  }, [addError, pointCloudLayers, createPointCloudLayer, mapRef]); // listen to point cloud layers

  const parcelsNow = useRef<OpenParcel[]>([]); // those in view, which change as the map moves
  // biome-ignore lint/correctness/useExhaustiveDependencies: mapInstanceId is an intentional trigger-only dep
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    const onClick = (e: maplibregl.MapMouseEvent) => {
      if (tappingRef.current) return; // the tap is for the line being drawn
      const thing = tappedThing(map, e.point, [ANSWER_FILL, outlineFill(FIELDS_SOURCE)]);
      selectFeature(thing);
      setTappedAt([e.lngLat.lng, e.lngLat.lat]);
      setTappedPhotos(photosUnder(map, e.point));
      setTappedOn(parcelAt(map, e.point, parcelsNow.current));
      if (thing) clearOfTheSheet();
    };

    map.on('click', onClick);
    return () => {
      map.off('click', onClick);
    };
  }, [mapRef, selectFeature, mapInstanceId, clearOfTheSheet]);

  // StyleBridge: replays imperative sources/layers after setStyle().
  // mapInstanceId ensures this re-runs when the map is destroyed/recreated.
  // biome-ignore lint/correctness/useExhaustiveDependencies: mapInstanceId is an intentional trigger-only dep
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapId) return;

    let bridge: StyleBridge | null = null;
    let cancelled = false;

    const setup = () => {
      if (cancelled) return;
      bridge = new StyleBridge(map);
      styleBridgeRef.current = bridge;
      if (replayEphemeralLayers) bridge.onStyleReset(replayEphemeralLayers);
    };

    if (map.isStyleLoaded()) {
      setup();
    } else {
      map.once('style.load', setup);
    }

    return () => {
      cancelled = true;
      map.off('style.load', setup);
      if (bridge) bridge.destroy();
      styleBridgeRef.current = null;
    };
  }, [mapRef, mapId, mapInstanceId, replayEphemeralLayers]);

  // Monotonically increasing counter that triggers style.json refetch.
  // Previously this counted activeActions with style_json, but since completed
  // actions are removed from the array, the counter would oscillate (N→N+1→N→N+1)
  // causing TanStack Query to serve stale cached results on the second refetch.
  const styleUpdateCounterRef = useRef(0);
  const prevStyleActionCountRef = useRef(0);
  const lastPresignedRefreshRef = useRef<number | null>(null);

  // A dropped connection: said once (NO_CONNECTION). While it lasts the server is asked every few seconds whether
  // it answers; when it does the line is taken away and the map sources that lost tiles are loaded afresh, so
  // nobody has to move the map to fill the holes. (Not map.refreshTiles nor source.setTiles: both make MapLibre
  // 5.18 reload a failed tile in place, it is then drawn before it has a picture and every frame throws
  // "Cannot read properties of undefined (reading 'bind')", seen in the browser test 2026-11-17.)
  const lostSourcesRef = useRef(new Set<string>());
  const connectionTimerRef = useRef<number | null>(null);
  const errorsRef = useRef(errors);
  errorsRef.current = errors;
  const watchForConnectionRef = useRef<() => void>(() => undefined);
  watchForConnectionRef.current = () => {
    if (connectionTimerRef.current !== null) return;
    const stop = () => {
      if (connectionTimerRef.current !== null) window.clearInterval(connectionTimerRef.current);
      connectionTimerRef.current = null;
    };
    const ask = async () => {
      try {
        const answer = await fetch('/healthz', { cache: 'no-store' });
        if (!answer.ok) return;
      } catch {
        return; // still no connection
      }
      if (connectionTimerRef.current === null) return; // already handled, or the map is gone
      stop();
      for (const error of errorsRef.current) if (error.message === NO_CONNECTION) dismissError(error.id);
      const map = mapRef.current;
      const lost = [...lostSourcesRef.current];
      lostSourcesRef.current.clear();
      if (!map?.style) return;
      // Each source that lost tiles forgets the tiles it holds and asks for them again as new ones.
      for (const sourceId of lost) map.style.tileManagers[sourceId]?.clearTiles();
      if (lost.length > 0) map.resize(); // the map then looks again at which tiles it needs
    };
    connectionTimerRef.current = window.setInterval(ask, 5000);
    connectionAskRef.current = ask;
  };
  const connectionAskRef = useRef<() => void>(() => undefined);
  useEffect(() => {
    // the browser says it is online again: ask at once instead of waiting for the next turn
    const onOnline = () => connectionAskRef.current();
    window.addEventListener('online', onOnline);
    return () => {
      window.removeEventListener('online', onOnline);
      if (connectionTimerRef.current !== null) window.clearInterval(connectionTimerRef.current);
      connectionTimerRef.current = null;
    };
  }, []);
  const [presignedRefreshTrigger, setPresignedRefreshTrigger] = useState(0);
  const styleUpdateCounter = useMemo(() => {
    const currentCount = activeActions.filter((a) => a.updates.style_json).length;
    if (currentCount > prevStyleActionCountRef.current) {
      // New style action arrived — bump the monotonic counter
      styleUpdateCounterRef.current += 1;
    }
    prevStyleActionCountRef.current = currentCount;
    return styleUpdateCounterRef.current;
  }, [activeActions]);

  // Use useQuery to fetch the style.json
  const { data: styleData, failureReason: styleTrouble } = useQuery({
    queryKey: ['mapStyle', mapId, styleUpdateCounter, presignedRefreshTrigger],
    queryFn: async () => {
      const url = new URL(`/api/maps/${mapId}/style.json`, window.location.origin);
      url.searchParams.set('only_show_inline_sources', 'true');
      const background = chosenBackground();
      if (background) url.searchParams.set('basemap', background);
      const response = await apiFetch(url.toString());
      if (!response.ok) {
        throw await serverError(response);
      }
      const style = await response.json();
      // Resolve relative tile URLs to absolute (MapLibre requires absolute URLs)
      const origin = window.location.origin;
      if (style.sources) {
        for (const src of Object.values(style.sources) as Record<string, unknown>[]) {
          if (Array.isArray(src.tiles)) {
            src.tiles = src.tiles.map((t: string) => (t.startsWith('/') ? `${origin}${t}` : t));
          }
        }
      }
      return style;
    },
    enabled: !!mapId, // Only run query when mapId is available
  });

  // Get current basemap from style metadata or default to first available
  const currentBasemap = useMemo(() => {
    if (styleData?.metadata?.current_basemap) {
      return styleData.metadata.current_basemap;
    }
    return availableBasemaps[0] || '';
  }, [styleData, availableBasemaps]);

  // Under the zoom buttons, the way back from anywhere: the view the map opened with, the farm's own figures in the key, and no parcel open.
  const layersNow = useRef(mapData?.layers);
  layersNow.current = mapData?.layers;
  const homeNow = useRef(land.home);
  homeNow.current = () => {
    closeParcel();
    land.home();
  };
  const ofAFarm = farmProject && !onlyPlaces(mapData?.layers ?? NO_LAYERS);
  // biome-ignore lint/correctness/useExhaustiveDependencies: a new map instance needs the button again
  useEffect(() => {
    const map = localMapRef.current;
    if (!map) return;
    const [name, says] = ofAFarm ? ['Whole farm', 'Show the whole farm'] : ['Whole map', 'Show everything on the map'];
    const whole = new MapButton({ icon: WHOLE, name, says }, () => {
      homeNow.current();
      const box = openingBox(layersNow.current ?? []);
      if (box)
        map.fitBounds(box, {
          padding: panelPadding(),
          maxZoom: OPENING_MAX_ZOOM,
          bearing: 0,
          pitch: map.getPitch(),
          duration: 700,
        });
    });
    map.addControl(whole, 'top-right');
    return () => {
      try {
        map.removeControl(whole);
      } catch {
        /* the map is gone already */
      }
    };
  }, [mapInstanceId, ofAFarm]);

  // Track whether initial zoom has been performed — using a ref avoids
  // re-triggering the setStyle effect when this flag changes.
  const openedRef = useRef<MLMap | null>(null); // the map that was put on its farm

  // The hidden layers, for code that must read them without running again when they change.
  // The map of the land that shows, on the day a person chose: drawn in place of its layer, which is then not.
  const landDay = useLandDay(mapRef.current, mapData?.layers ?? NO_LAYERS, hiddenLayerIDs, land);
  const landDayOver = landDay?.day ? landDay.layerId : null;
  const listed = !!mapData;
  const notDrawn = useMemo<Hidden>(
    () => (!listed ? null : landDayOver ? [...hiddenLayerIDs, landDayOver] : hiddenLayerIDs),
    [listed, hiddenLayerIDs, landDayOver],
  );
  const hiddenLayerIDsRef = useRef(notDrawn);
  hiddenLayerIDsRef.current = notDrawn;

  // Apply the map style when styleData changes.
  // IMPORTANT: We inject paint overrides (choropleth, color, opacity) into the
  // style JSON *before* calling setStyle() so they survive the MapLibre diff.
  // Previously, overrides set via setPaintProperty were wiped on every setStyle()
  // call, and the styledata replay had a race condition with the diff engine.
  // biome-ignore lint/correctness/useExhaustiveDependencies: paintOverridesRef is a stable ref read inside the effect
  useEffect(() => {
    const map = localMapRef.current;
    if (!map || !styleData) return;

    try {
      // Preserve globe projection across setStyle — setStyle resets to mercator
      // if the style spec has no projection field, losing any globe toggle the user set.
      const currentProjection = map.getProjection();

      // Deep-clone the style so we don't mutate the TanStack Query cache,
      // then inject any active paint overrides (choropleth expressions, colors,
      // opacity) directly into the layer paint properties.
      const style = JSON.parse(JSON.stringify(styleData));
      injectOverridesIntoStyle(style, paintOverridesRef.current);
      // A fresh style from the server shows every layer: keep the hidden ones hidden.
      hideInStyle(style, hiddenLayerIDsRef.current);

      // Inject invisible fill layers for polygon sources that only have line
      // layers. Without a fill layer, queryRenderedFeatures only returns hits
      // on the thin outline pixels, making it nearly impossible to click a
      // feature inside the polygon.
      if (style.layers && style.sources) {
        const sourcesWithFill = new Set<string>();
        const sourcesWithLine = new Map<string, { sourceLayer?: string; idx: number }>();
        for (let i = 0; i < style.layers.length; i++) {
          const l = style.layers[i];
          if (!l.source || typeof l.source !== 'string' || !l.source.startsWith('L')) continue;
          if (l.type === 'fill') sourcesWithFill.add(l.source);
          if (l.type === 'line' && !sourcesWithFill.has(l.source)) {
            sourcesWithLine.set(l.source, { sourceLayer: l['source-layer'], idx: i });
          }
        }
        // For sources that have line but no fill, insert an invisible fill before the line
        for (const [src, info] of sourcesWithLine) {
          if (sourcesWithFill.has(src)) continue;
          const invisibleFill: Record<string, unknown> = {
            id: `${src}${CLICK_FILL}`,
            type: 'fill',
            source: src,
            paint: { 'fill-color': '#000', 'fill-opacity': 0 },
          };
          if (info.sourceLayer) invisibleFill['source-layer'] = info.sourceLayer;
          style.layers.splice(info.idx, 0, invisibleFill);
        }
      }

      // Update the style using setStyle
      changeStyle(map, style);
      map.once('idle', () => {
        try {
          trackH3RenderVerification(map, project.id, mapId);
        } catch (err) {
          trackError('map_h3_render_verification_failed', err, {
            project_id: project.id,
            map_id: mapId,
          });
        }
      });

      // Re-apply non-mercator projection after the style finishes loading
      if (currentProjection?.type && currentProjection.type !== 'mercator') {
        map.once('style.load', () => {
          map.setProjection(currentProjection);
        });
      }
    } catch (err) {
      console.error('Error updating style:', err);
      addError('The map did not update. ' + (err instanceof Error ? err.message : String(err)), true);
    }
  }, [styleData, addError, mapId, project.id]); // Only re-run when actual style data changes

  // the farm is shown in the room the key of its maps leaves (drawerPadding)
  const landsShown = useMemo(
    () => (mapData?.layers ?? NO_LAYERS).filter((layer) => landLayer(layer) && !hiddenLayerIDs.includes(layer.id)),
    [mapData?.layers, hiddenLayerIDs],
  );
  const withKey = landsShown.length > 0;
  useEffect(() => {
    keyOnMap(withKey);
    return () => keyOnMap(false);
  }, [withKey]);
  useRoomForKey(
    mapRef,
    withKey,
    useMemo(() => openingBox(landsShown), [landsShown]),
  );

  // Open on the farm when the map's style and its layers are both here (see openingView): once for each map, as adding a
  // point cloud makes the map anew.
  useEffect(() => {
    const map = localMapRef.current;
    if (!map || !styleData || !mapData || openedRef.current === map) return;
    openedRef.current = map;
    keyOnMap(withKey);
    const box = openingBox(mapData.layers ?? []);
    const view = { pitch: styleData.pitch || 0, bearing: styleData.bearing || 0 };
    if (box)
      map.fitBounds(box, {
        padding: panelPadding(),
        maxZoom: OPENING_MAX_ZOOM,
        animate: false,
        ...view,
      });
    else if (styleData.center && styleData.zoom !== undefined) map.jumpTo({ center: styleData.center, zoom: styleData.zoom, ...view });
  }, [styleData, mapData, withKey]);

  // Load legend symbols separately — depends on mapData but should NOT
  // trigger a full setStyle() call (which wipes paint overrides).
  useEffect(() => {
    const map = localMapRef.current;
    if (!map || !styleData) return;
    loadLegendSymbols(map);
  }, [loadLegendSymbols, styleData]);

  // Refresh deck.gl overlay when 3D agri layers appear/change
  // biome-ignore lint/correctness/useExhaustiveDependencies: pointCloudLayers handled in map load
  useEffect(() => {
    if (!deckOverlayRef.current || deckgl3dLayers.length === 0) return;
    let cancelled = false;

    (async () => {
      try {
        const overlaidAgriLayers = await Promise.all(
          deckgl3dLayers.map((layer) =>
            createAgriIndicesLayer(layer.id, `/api/layer/${layer.id}.geojson`).catch((err) => {
              console.error(`Error refreshing agri 3D layer for ${layer.id}:`, err);
              return null;
            }),
          ),
        );
        if (cancelled) return;

        // Re-create point cloud layers too so they're not lost
        const overlaidPCLayers = await Promise.all(pointCloudLayers.map((layer) => createPointCloudLayer(layer)));
        if (cancelled) return;

        const allDeckLayers = [...overlaidPCLayers, ...overlaidAgriLayers].filter(Boolean);
        deckOverlayRef.current.setProps({ layers: allDeckLayers });
      } catch (err) {
        console.error('Error refreshing deck.gl 3D layers:', err);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [deckgl3dLayers]);

  useEffect(() => {
    const map = localMapRef.current;
    if (!map) return;

    // Not gated on map.isStyleLoaded(): that is false whenever a tile is still loading, which on a slow
    // connection is most of the time, and the hide was then dropped (the live site, 2026-11-19).
    const applyVisibility = () => {
      let layers: LayerSpecification[] | undefined;
      try {
        layers = map.getStyle()?.layers;
      } catch {
        return; // no style yet: 'style.load' below applies it
      }
      for (const layer of layers ?? []) {
        if (!('source' in layer) || !layer.source) continue;
        const visibility = isHidden(layer, notDrawn) ? 'none' : 'visible';
        if ((layer.layout?.visibility ?? 'visible') === visibility) continue;
        try {
          map.setLayoutProperty(layer.id, 'visibility', visibility);
        } catch {
          // layer may have been removed between getStyle() and setLayoutProperty()
        }
      }
    };

    applyVisibility();
    // A full style load draws the layers afresh.
    map.on('style.load', applyVisibility);

    return () => {
      map.off('style.load', applyVisibility);
    };
  }, [notDrawn]);

  // Update the points source when pointer positions change
  useEffect(() => {
    const map = localMapRef.current;
    if (map && map.isStyleLoaded()) {
      const source = map.getSource('pointer-positions');
      if (source) {
        (source as maplibregl.GeoJSONSource).setData(pointsGeoJSON);
      }
    }
  }, [pointsGeoJSON]);

  const [inputValue, setInputValue] = useState('');
  // The question just sent, shown in the conversation at once (the drawer): the server's copy comes a moment later.
  // It is the reader's line until the conversation gains a question: `after` is how many it held when this was sent.
  const [pendingQuestion, setPendingQuestion] = useState<PendingQuestion | null>(null);
  const held = questionsHeld(mapTree);
  const readyStateRef = useRef<number>(readyState);

  useEffect(() => {
    readyStateRef.current = readyState;
  }, [readyState]);

  /** Sends a question to Sage. `typed`: what the person wrote themselves, put back in the box when it could not be sent. */
  const sendMessage = async (text: string, typed = '') => {
    if (!text.trim()) return;
    const messageStartedAt = Date.now();
    const trimmedText = text.trim();
    const clientTurnId = createAnalyticsTurnId();
    track('sage_message_submitted', {
      project_id: project.id,
      map_id: mapId,
      conversation_id: conversationId ?? null,
      client_turn_id: clientTurnId,
      had_existing_conversation: conversationId !== null,
      message_length: trimmedText.length,
      selected_feature_present: Boolean(selectedFeature),
      viewport_bounds_present: Boolean(mapRef.current),
      websocket_ready: readyStateRef.current === ReadyState.OPEN,
    });

    setInputValue(''); // Clear input after preparing to send
    const giveBack = () => setInputValue((now) => now || typed);
    setPendingQuestion({ text: trimmedText, after: held });

    const userMessage: ChatCompletionUserMessageParam = {
      role: 'user',
      content: trimmedText,
    };

    // Create and add ephemeral action
    const actionId = `send-message-${Date.now()}`;
    const sendingAction: EphemeralAction = {
      map_id: mapId,
      ephemeral: true,
      action_id: actionId,
      action: 'Sending message to Sage...',
      timestamp: new Date().toISOString(),
      completed_at: null,
      layer_id: null,
      status: 'active',
      updates: {
        style_json: false,
      },
    };

    try {
      let conversationIdToUse: number | null = conversationId;

      // If no conversation, create one first
      if (conversationIdToUse === null) {
        const conversationStartedAt = Date.now();
        // Creating conversation also an ephemeral action
        const createConversationAction: EphemeralAction = {
          map_id: mapId,
          ephemeral: true,
          action_id: `create-conversation-${Date.now()}`,
          action: 'Creating new conversation...',
          timestamp: new Date().toISOString(),
          completed_at: null,
          layer_id: null,
          status: 'active',
          updates: {
            style_json: false,
          },
        };
        setActiveActions((prev) => [...prev, createConversationAction]);

        const createResp = await apiFetch(`/api/conversations`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_id: project.id }),
        });
        if (!createResp.ok) {
          throw await serverError(createResp);
        }
        const newConv = (await createResp.json()) as Conversation;
        conversationIdToUse = newConv.id;
        setConversationId(conversationIdToUse);
        trackDuration('sage_conversation_created', conversationStartedAt, {
          project_id: project.id,
          map_id: mapId,
          conversation_id: conversationIdToUse,
          client_turn_id: clientTurnId,
        });

        // Wait briefly for websocket to connect to the new conversation
        const maxWaitMs = 10000;
        const start = Date.now();
        while (Date.now() - start < maxWaitMs && readyStateRef.current !== ReadyState.OPEN) {
          await new Promise((r) => setTimeout(r, 100));
        }
        setActiveActions((prev) => prev.filter((a) => a.action_id !== createConversationAction.action_id));
      }

      setActiveActions((prev) => [...prev, sendingAction]);

      const sendBody: MessageSendRequest = {
        message: userMessage,
        selected_feature: null,
        client_turn_id: clientTurnId,
      };
      if (selectedFeature) {
        sendBody.selected_feature = {
          layer_id: selectedFeature.source,
          attributes: selectedFeature.properties,
        };
      }
      if (mapRef.current) {
        const b = mapRef.current.getBounds();
        sendBody.viewport_bounds = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
      }

      const response = await sendWhenFree(conversationIdToUse, () =>
        apiFetch(`/api/maps/conversations/${conversationIdToUse}/maps/${mapId}/send`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify(sendBody),
        }),
      );

      if (response.ok) {
        await response.json();
        trackDuration('sage_message_send_succeeded', messageStartedAt, {
          project_id: project.id,
          map_id: mapId,
          conversation_id: conversationIdToUse,
          client_turn_id: clientTurnId,
          selected_feature_present: Boolean(selectedFeature),
          viewport_bounds_present: Boolean(sendBody.viewport_bounds),
        });
        invalidateProjectData();
      } else if (response.status === 401) {
        // Session expired during chat send. Give a clear, actionable message.
        trackError('sage_message_send_failed', new Error(`HTTP ${response.status}`), {
          project_id: project.id,
          map_id: mapId,
          conversation_id: conversationIdToUse,
          client_turn_id: clientTurnId,
          http_status: response.status,
        });
        addError('Your session has expired. Please refresh the page to continue chatting.', true);
        setPendingQuestion(null);
        giveBack();
        return;
      } else {
        // the server's own words, or a plain line with the status (never a gateway's "Bad Gateway")
        throw await serverError(response);
      }
    } catch (error) {
      setPendingQuestion(null); // it was not sent: the box says why, and the question is not shown as asked
      giveBack();
      const msg = error instanceof Error ? error.message : 'Network error';
      trackError('sage_message_send_failed', error, {
        project_id: project.id,
        map_id: mapId,
        conversation_id: conversationId ?? null,
        client_turn_id: clientTurnId,
        duration_ms: Math.max(0, Math.round(Date.now() - messageStartedAt)),
        selected_feature_present: Boolean(selectedFeature),
      });
      // Translate cryptic "Token expired" into actionable message
      if (msg.toLowerCase().includes('token expired') || msg.toLowerCase().includes('unauthorized')) {
        addError('Your session has expired. Please refresh the page to continue chatting.', true);
      } else {
        addError(msg, true);
      }
    } finally {
      // Remove the ephemeral action when done
      // and the "Creating new conversation..." line, which stayed (Sage "working...") when making it failed
      setActiveActions((prev) => prev.filter((a) => a.action_id !== actionId && !a.action_id.startsWith('create-conversation-')));
    }
  };

  /** A question from a card or a field: it is sent, and with the one drawer Sage's side is shown for the answer. */
  const askSage = (prompt: string, typed?: string) => {
    if (oneDrawer) openTool('sage');
    void sendMessage(prompt, typed);
  };

  /** The question box is done with: empty, and a phone puts its keyboard away. */
  const cardTaken = useCallback(() => askCard(null), [askCard]);
  const openAskedCard = (card: AnswerCard) => {
    if (!(mapData?.layers ?? NO_LAYERS).some((layer) => layer.id === card.layer_id)) {
      addError('The photo of this answer is no longer on the map.');
      return;
    }
    if (hiddenLayerIDs.includes(card.layer_id)) toggleLayerVisibility(card.layer_id); // the answer is seen on its photo
    askCard({ ...card });
    if (oneDrawer) openTool('questions');
  };
  const leaveAskBox = () => {
    setInputValue('');
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
  };

  /** A question typed on the map: kept with the photo to learn what people ask, and sent. */
  const askOwn = (question: string) => {
    const photo = (mapData?.layers ?? []).find((l) => l.type === 'raster' && !hiddenLayerIDs.includes(l.id));
    if (photo) rememberAsked(`/api/layer/${encodeURIComponent(photo.id)}`, question);
    leaveAskBox();
    askSage(asSent(question, asked), question);
  };

  // Handle input submission
  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    // with the one drawer the box is a form: Enter submits it, like its send button
    if (oneDrawer) return;
    if (e.key === 'Enter' && inputValue.trim()) {
      sendMessage(asSent(inputValue, underChat), inputValue);
      setInputValue('');
    }
  };

  // Effect to log when attribute table is opened/closed
  useEffect(() => {
    if (showAttributeTable && selectedLayer) {
      // Debug: Opening attributes for layer
    }
  }, [showAttributeTable, selectedLayer]);

  // Find the last message in the conversation history
  const lastMsg: SanitizedMessage | undefined = mapTree?.tree
    .find((node) => node.map_id === mapId)
    ?.messages.sort((a, b) => {
      if (a.created_at && b.created_at) {
        return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      }
      return 0;
    })[0];

  // Determine the last assistant message to display. Only show if it's the very
  // last message in the conversation and has text content.
  const lastAssistantMsg: string | undefined = lastMsg && lastMsg.role === 'assistant' ? lastMsg.content : undefined;

  // especially chat disconnected errors happen all the time and shouldn't
  // override the text box
  const criticalErrors = errors.filter((e) => e.shouldOverrideMessages);
  // where they are said: see the strip on the map below
  const errorsOnMap = oneDrawer ? drawer.active !== 'sage' : narrowScreen;
  // While the browser knows it has no connection that is one line on the map, for as long as it is so: what then fails to
  // load fails for that reason and is not said again.
  const offline = useOffline() || serverIsAway(styleTrouble);
  const troubles = offline ? criticalErrors.filter((e) => e.message !== NO_CONNECTION) : criticalErrors;

  // The chat as the photo screen sees it: it asks Sage here and shows the answer next to the photo.
  const sageLink: SageLink = {
    mapId,
    reply: lastAssistantMsg,
    replyMessageId: lastMsg && lastMsg.role === 'assistant' ? lastMsg.id : undefined,
    waiting: !!lastMsg && (lastMsg.role === 'user' || lastMsg.role === 'tool' || (lastMsg.role === 'assistant' && !lastMsg.content)),
    streamingText,
    actions: activeActions,
    errors: criticalErrors,
    send: sendMessage,
  };

  const sageBusy = sageWorking(sageLink.waiting, streamingText, activeActions, criticalErrors);
  const photoOnMap = (mapData?.layers ?? []).some((l) => l.type === 'raster');
  const photosAt = useMemo(() => photoBoxes(mapData?.layers ?? []), [mapData?.layers]);
  const farmPhotoIds = farmPhotos(mapData?.layers ?? []).map((photo) => photo.id);
  const parcels = useParcelsInView(mapRef.current, farmProject, parcelSwitch[0]);
  parcelsNow.current = parcels.parcels;
  const landByParcel = useLandByParcel(farmPhotoIds, parcels.there, inFields, openParcel);
  // A camera point of a photo inspection shows its photo in the feature panel.
  const selectedPhotoUrl = selectedFeature ? inspectionPhotoUrl(selectedFeature.source, selectedFeature.properties) : null;
  const selectedPhoto = selectedFeature ? inspectionPhoto(selectedFeature.source, selectedFeature.properties) : null;
  const photoAt = tappedPhotos.findIndex((f) => inspectionPhotoUrl(f.source, f.properties) === selectedPhotoUrl);
  // the parcel or place a question goes out under the name of: it stands over the question box in Sage's panel, with its maps
  const landOfQuestion = selectedFeature || picked ? null : landAsked(openParcel, land, mapData?.layers ?? NO_LAYERS);
  const noMaps = useNoMaps(landOfQuestion?.photo);
  const asked: Asked = {
    tapped: selectedFeature && (selectedPhotoUrl ? 'photo' : 'thing'),
    land:
      picked ??
      (landOfQuestion && {
        name: landOfQuestion.name,
        about: landAbout(landOfQuestion.photo),
        tapped: true,
        place: !landOfQuestion.photo.startsWith(parcelLand('')),
      }),
    farm: farmProject,
  };
  const seeLand = ({ photo }: { photo: string }) => {
    const box = openParcel ? bbox(openParcel.parcel) : landBounds(mapData?.layers ?? NO_LAYERS, photo);
    if (box && mapRef.current) bringIntoSight(mapRef.current, box as [number, number, number, number]);
  };
  const leaveLand = ({ photo }: { photo: string }) => {
    closeParcel();
    land.leave(photo);
  };
  const own = picked && { ...picked.facts, name: picked.name, photo: picked.photo };
  const lands = mapData ? { map: mapData, land, onAdded: invalidateMapData } : null;
  // not twice: beside the card Sage's panel has them
  const parcelMaps = openParcel && lands && drawer.active !== 'sage' && (
    <ParcelMaps key={openParcel.parcel.properties.upi} open={openParcel} {...lands} />
  );
  const underChat: Asked = { ...asked, inChat: conversationId !== null };

  return (
    <MapDrawerProvider drawer={drawer}>
      <LandPlacesProvider value={landByParcel.places}>
        {oneDrawer && <MapDrawer drawer={drawer} />}
        <div className={`relative map-container ${className} grow min-w-0 max-h-dvh`} style={{ width, height }}>
          <div ref={mapContainerRef} style={{ width: '100%', height: '100%', minHeight: '100dvh' }} className="bg-slate-950" />
          <AdminLevelsOverlay
            key={`admin-${mapInstanceId}`}
            map={mapRef.current}
            projectId={project.id}
            photos={photosAt}
            quiet={mapQuiet || (itsCard !== null && window.innerWidth < WIDE_PX)}
            lines={borders[0]}
            onPlace={oneDrawer ? setPlace : undefined}
          />
          {oneDrawer && !tappingField && (
            <MapHeader projectId={project.id} title={project.title} place={openParcel ? parcelPlace(openParcel) : place} />
          )}
          {noMap && (
            <div className="absolute inset-0 z-10 grid place-items-center p-6">
              <div className="max-w-[26rem]">
                <TroubleBox>{noMap}</TroubleBox>
              </div>
            </div>
          )}
          {/* put away, not unmounted: an open card or legend is as it was when the panels come back */}
          <div className={mapQuiet ? 'hidden' : 'contents'} data-testid="map-panels">
            <MapLegends
              key={mapInstanceId}
              map={mapRef.current}
              over={oneDrawer ? (drawer.active ?? itsCard) : null}
              own={own}
              dates={landDay}
              lands={lands}
            />
            <ToolSlot tool="questions">
              <DroneCards
                key={`cards-${mapInstanceId}`}
                map={mapRef.current}
                layers={mapData?.layers ?? []}
                hiddenLayerIDs={hiddenLayerIDs}
                historyOpen={mobileWorkspacePanel === 'history'}
                chatsHidden={chatsHidden}
                onAskSage={askSage}
                onAnswerOnPhoto={setAnswerOnPhoto}
                fieldInUse={fieldInUse}
                fieldAtWork={fieldAtWork}
                onPlotPicked={setPickedPlot}
                onPlotMoving={setMovingPlot}
                onAsks={setPhotoAsks}
                landDay={landDay}
                parcelsNumbered={parcels.there && parcelSwitch[0]}
                parcelOpen={openParcel?.parcel.properties.upi ?? null}
                onParcelTaken={closeParcel}
                offer={{ slot: offerSlot, typed: inputValue, onTaken: leaveAskBox }}
                asked={cardAsked}
                onAskedTaken={cardTaken}
              />
            </ToolSlot>
            {!farmProject && (
              <ToolSlot tool="questions">
                <TowerCards
                  key={`towers-${mapInstanceId}`}
                  map={mapRef.current}
                  layers={mapData?.layers ?? []}
                  hiddenLayerIDs={layersSwitchedOff}
                  historyOpen={mobileWorkspacePanel === 'history'}
                  chatsHidden={chatsHidden}
                  onAskSage={askSage}
                  sage={sageLink}
                />
              </ToolSlot>
            )}
            {!farmProject && (
              <CloseLookBubbles
                key={`close-look-${mapInstanceId}`}
                map={mapRef.current}
                layers={mapData?.layers ?? []}
                hiddenLayerIDs={layersSwitchedOff}
              />
            )}
          </div>
          {/* What went wrong is said under the map's name, beside the buttons that move the map. (Until 2026-12-22 at the
            foot, which the question box now covers, and on a phone over those buttons.) Not while Sage's side is open:
            it says it there, and twice is noise. */}
          {(offline || (errorsOnMap && troubles.length > 0)) && (
            <div className="absolute top-20 left-3 z-30 flex w-[min(34rem,calc(100%-5.25rem))] flex-col gap-1.5">
              {offline && <TroubleBox>{NO_CONNECTION}</TroubleBox>}
              {(errorsOnMap ? troubles : []).map((error) => (
                <TroubleBox key={error.id} onDismiss={() => dismissError(error.id)}>
                  {error.message}
                </TroubleBox>
              ))}
            </div>
          )}
          {!oneDrawer && !tappingField && (
            <button
              type="button"
              className="absolute bottom-24 left-4 z-40 flex h-9 items-center gap-2 rounded-full border border-white/10 bg-panel/95 px-3.5 text-[13px] font-semibold text-fg shadow-md hover:border-caramel/60 cursor-pointer"
              onClick={() => setPanelsHidden(!panelsHidden)}
              aria-pressed={panelsHidden}
              title={panelsHidden ? 'Show the layers, cards and Sage box again' : 'Put the panels away to see the whole map'}
            >
              {panelsHidden ? <Eye className="size-4 text-caramel" /> : <EyeOff className="size-4 text-caramel" />}
              {panelsHidden ? 'Show panels' : 'Hide panels'}
            </button>
          )}
          <ToolSlot tool="fields">
            <FieldTaps
              key={`field-taps-${mapInstanceId}`}
              map={mapRef.current}
              layers={mapData?.layers ?? []}
              hiddenLayerIDs={hiddenLayerIDs}
              onTapping={setFieldAtWork}
              onBusy={onFieldInUse}
              onPicked={setPickedField}
              onAskSage={askSage}
              answerOnPhoto={answerOnPhoto}
              plotPicked={pickedPlot !== null}
              paused={movingPlot}
              landDay={landDay}
            />
          </ToolSlot>
          <TerrainOverlay key={`terrain-${mapInstanceId}`} map={mapRef.current} on={hills[0]} />
          <div className={`contents ${oneDrawer && drawer.active ? 'max-lg:hidden' : ''}`}>
            <ParcelLines
              key={`parcels-${mapInstanceId}`}
              map={mapRef.current}
              seen={parcels}
              on={parcels.there && parcelSwitch[0]}
              open={openParcel}
              onOpen={onOpenParcel}
              drawing={tappingField}
              inFields={inFields}
              card={oneDrawer && overMap !== null}
              sheet={drawer.active !== null}
              lit={picked === null}
              numbered={inFields || farmPhotoIds.length === 0 || (openParcel !== null && drawer.active !== 'questions')}
              more={parcelMore}
              onMore={(more) => setToldMoreOf(more ? (openParcel?.parcel.properties.upi ?? null) : null)}
              maps={parcelMaps}
              onZoom={zoomToLand}
            />
          </div>
          {parcels.there && (
            <ToolSlot tool="fields">
              <LandByParcel
                map={mapRef.current}
                seen={parcels}
                on={parcelSwitch[0]}
                open={openParcel}
                onOpen={setOpenParcel}
                lands={landByParcel.lands}
                fieldsKnown={landByParcel.fieldsKnown}
                setPlace={landByParcel.setPlace}
                onZoom={zoomToLand}
                hidden={picked !== null || fieldInUse}
                maps={parcelMaps}
              />
            </ToolSlot>
          )}
          {oneDrawer && mayEdit && drawer.active !== 'sage' && !tappingField && (
            <AskBar
              placeholder={boxSays(asked)}
              value={inputValue}
              onChange={setInputValue}
              onAsk={askOwn}
              slot={setOfferSlot}
              drawerOpen={drawer.active !== null}
            />
          )}

          {/* Render the attribute table if showAttributeTable is true */}
          {selectedLayer && (
            <div className="absolute top-1/2 left-1/2 transform -translate-x-1/2 -translate-y-1/2 z-50 w-4/5 max-w-4xl">
              <AttributeTable layer={selectedLayer} isOpen={showAttributeTable} onClose={() => setShowAttributeTable(false)} />
            </div>
          )}

          {mapData && openDropzone && (
            <>
              <button
                type="button"
                hidden={oneDrawer}
                className="absolute top-4 left-4 z-40 flex size-9 items-center justify-center rounded-md bg-background text-foreground shadow-md sm:hidden"
                onClick={() => setMobileWorkspacePanel((current) => toggleMobileWorkspacePanel(current, 'layers'))}
                aria-label={mobileWorkspacePanel === 'layers' ? 'Close layers' : 'Open layers'}
                title={mobileWorkspacePanel === 'layers' ? 'Close layers' : 'Open layers'}
              >
                {mobileWorkspacePanel === 'layers' ? <X className="size-5" /> : <Layers3 className="size-5" />}
              </button>
              <div
                className={
                  oneDrawer ? 'contents' : mapClear ? 'hidden' : `${mobileWorkspacePanel === 'layers' ? 'block' : 'hidden'} sm:block`
                }
              >
                <ToolSlot tool="layers">
                  <LayerList
                    project={project}
                    currentMapData={mapData}
                    mapRef={mapRef}
                    openDropzone={openDropzone}
                    addTakenPhotos={addTakenPhotos}
                    isInConversation={conversationId !== null}
                    readyState={readyState}
                    activeActions={activeActions}
                    setShowAttributeTable={setShowAttributeTable}
                    setSelectedLayer={setSelectedLayer}
                    updateMapData={invalidateMapData}
                    layerSymbols={layerSymbols}
                    uploadingFiles={uploadingFiles}
                    hiddenLayerIDs={hiddenLayerIDs}
                    toggleLayerVisibility={toggleLayerVisibility}
                    land={farmProject ? land : undefined}
                    errors={errors}
                    loadingLayerIDs={loadingLayerIDs}
                    paintOverrides={paintOverrides}
                    onLayerOpacityChange={setLayerOpacity}
                    onLayerColorChange={setLayerColor}
                    ground={{
                      borders,
                      hills,
                      parcels: parcels.there ? parcelSwitch : undefined,
                      background: {
                        names: availableBasemaps,
                        labels: basemapDisplayNames,
                        current: background ?? currentBasemap,
                        onChoose: (name) => void handleBasemapChange(name),
                      },
                    }}
                  />
                </ToolSlot>
              </div>
            </>
          )}
          <button
            type="button"
            hidden={oneDrawer}
            className="absolute top-4 right-16 z-40 flex size-9 items-center justify-center rounded-md bg-background text-foreground shadow-md xl:hidden"
            onClick={() => setMobileWorkspacePanel((current) => toggleMobileWorkspacePanel(current, 'history'))}
            aria-label="Open chat history"
            title="Open chat history"
          >
            <History className="size-5" />
          </button>
          {!oneDrawer && chatsHidden && (
            <button
              type="button"
              className="absolute top-4 right-16 z-40 hidden h-9 items-center gap-2 rounded-full border border-white/10 bg-panel/95 px-3.5 text-[13.5px] font-semibold text-fg shadow-md hover:border-caramel/60 xl:flex cursor-pointer"
              onClick={() => setChatsHidden(false)}
              aria-label="Show chats"
              title="Show chats"
            >
              <PanelRightOpen className="size-4 text-caramel" />
              Chats
            </button>
          )}
          {selectedFeature && (
            <div className={`contents ${oneDrawer && drawer.active ? 'max-lg:hidden' : ''}`}>
              <FeaturePanel
                layerName={shortName(mapData?.layers?.find((l) => l.id === selectedFeature.source))}
                properties={selectedFeature.properties}
                photoUrl={selectedPhotoUrl}
                photo={selectedPhoto}
                among={
                  photoAt >= 0 && tappedPhotos.length > 1
                    ? {
                        at: photoAt,
                        count: tappedPhotos.length,
                        step: (by) => selectFeature(tappedPhotos[(photoAt + by + tappedPhotos.length) % tappedPhotos.length]),
                      }
                    : undefined
                }
                on={tappedOn && { name: parcelName(tappedOn), open: () => onOpenParcel(tappedOn) }}
                onZoom={() => zoomToLand(selectedFeature.geometry)}
                onClose={() => selectFeature(null)}
              />
            </div>
          )}
          {/* Without the drawer: Sage's answer is a card over the map. It steps aside only while a field is being
            outlined: with "Hide panels" it stays, since a question asked about a field still needs its answer seen.
            With the one drawer there is no card: the answer is read in the conversation, once. */}
          {!oneDrawer && (
            <div className={tappingField ? 'hidden' : 'contents'}>
              <SageReply
                reply={lastAssistantMsg}
                replyMessageId={sageLink.replyMessageId}
                mapId={mapId}
                waiting={sageLink.waiting}
                streamingText={streamingText}
                actions={activeActions}
                errors={troubles}
                errorsElsewhere={errorsOnMap}
                cancelling={isCancelling}
                onCancel={() => setIsCancelling(true)}
                onDismissError={dismissError}
                centered={chatsHidden}
              />
            </div>
          )}
          {!oneDrawer && (
            <div
              className={`z-30 absolute bottom-12 left-1/2 ${chatsHidden ? '' : 'xl:left-3/5'} transform -translate-x-1/2 w-[calc(100%-1rem)] sm:w-4/5 max-w-[34rem] ${mapClear ? 'hidden' : 'flex'} items-center min-h-12 rounded-[18px] border border-white/10 bg-panel/95 shadow-[0_12px_32px_rgba(0,0,0,0.45)] backdrop-blur-xl focus-within:border-caramel/60`}
            >
              <Input
                className={`flex-1 h-12 border-none shadow-none !bg-transparent px-4 text-[15px] text-fg placeholder:text-fg-subtle focus:!ring-0 focus:!ring-offset-0 focus-visible:!ring-0 focus-visible:!ring-offset-0 focus-visible:!outline-none`}
                placeholder={boxSays(underChat)}
                value={inputValue}
                onChange={(e) => setInputValue(e.target.value)}
                onKeyDown={handleKeyDown}
              />
            </div>
          )}
        </div>

        <ToolSlot tool="sage">
          <div
            className={
              oneDrawer
                ? 'flex min-h-0 flex-1 flex-col'
                : `${mobileWorkspacePanel === 'history' ? 'fixed' : 'hidden'} inset-y-0 right-0 z-50 w-[min(22rem,calc(100%-1rem))] bg-background shadow-xl xl:static ${chatsHidden ? 'xl:hidden' : 'xl:block'} xl:w-96 xl:shrink-0 xl:shadow-none`
            }
          >
            <button
              type="button"
              hidden={oneDrawer}
              className="absolute top-4 right-4 z-10 flex size-8 items-center justify-center rounded-md bg-gray-700 text-gray-100 shadow xl:hidden"
              onClick={() => setMobileWorkspacePanel(null)}
              aria-label="Close chat history"
              title="Close chat history"
            >
              <X className="size-4" />
            </button>
            <VersionVisualization
              mapTree={mapTree}
              conversationId={conversationId}
              currentMapId={mapId}
              conversations={conversations}
              conversationsEnabled={conversationsEnabled}
              setConversationId={(id) => {
                setPendingQuestion(null); // the reader went to another chat: the question belongs to the one left
                setConversationId(id);
              }}
              activeActions={activeActions}
              // the drawer has its own close button: a second one here would do the same thing
              onClose={oneDrawer ? undefined : () => setChatsHidden(true)}
              busy={sageBusy}
              pendingQuestion={pendingText(pendingQuestion, held)}
              starters={
                landOfQuestion
                  ? landOfQuestion.none || noMaps
                    ? []
                    : landStarters(landOfQuestion)
                  : listed // whether a drone map is there decides which questions are offered
                    ? sageStarters(farmProject, photoOnMap, photoAsks)
                    : []
              }
              onAsk={(question) => void sendMessage(question)}
              onCard={openAskedCard}
              live={
                <SageLive
                  waiting={sageLink.waiting}
                  streamingText={streamingText}
                  actions={activeActions}
                  errors={troubles}
                  errorsElsewhere={errorsOnMap}
                  onDismissError={dismissError}
                />
              }
            />
          </div>
        </ToolSlot>

        {/* The question box is the last thing in Sage's column, as in every chat, and after it for the Tab key too: Enter or the
          button sends, and while Sage works the same button stops it. (order-last: were the chat drawn anew, it would come after.) */}
        {oneDrawer && (
          <ToolSlot tool="sage">
            <div className="order-last flex w-full shrink-0 flex-col rounded-[18px] border border-white/10 bg-panel has-[input:focus]:border-caramel/60">
              {landOfQuestion && lands && (
                <LandInChat
                  key={landOfQuestion.photo}
                  of={landOfQuestion}
                  dates={landDay}
                  onSee={() => seeLand(landOfQuestion)}
                  onLeave={() => leaveLand(landOfQuestion)}
                  {...lands}
                />
              )}
              <form
                className="flex min-h-12 items-center pr-1.5"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (inputValue.trim()) void sendMessage(asSent(inputValue, underChat), inputValue);
                }}
              >
                {conversationId !== null && readyState !== ReadyState.OPEN && (
                  <span role="status" className="inline-flex shrink-0 items-center gap-1.5 pl-4 text-[13px] text-warn">
                    <SignalLow className="size-4" aria-hidden="true" />
                    Reconnecting…
                  </span>
                )}
                <Input
                  className="flex-1 h-12 border-none shadow-none !bg-transparent px-4 text-[15px] text-ellipsis text-fg placeholder:text-fg-subtle focus:!ring-0 focus:!ring-offset-0 focus-visible:!ring-0 focus-visible:!ring-offset-0 focus-visible:!outline-none"
                  placeholder={boxSays(underChat)}
                  aria-label="Ask Sage"
                  value={inputValue}
                  onChange={(e) => setInputValue(e.target.value)}
                />
                {sageBusy ? (
                  <button
                    type="button"
                    aria-label={isCancelling ? 'Stopping Sage' : 'Stop Sage'}
                    title={isCancelling ? 'Stopping…' : 'Stop'}
                    disabled={isCancelling}
                    onClick={() => setIsCancelling(true)}
                    className="relative after:absolute after:-inset-1 flex size-9 shrink-0 items-center justify-center rounded-full bg-raised text-fg hover:bg-white/[0.12] disabled:opacity-50 cursor-pointer disabled:cursor-default"
                  >
                    <Square className="size-3.5 fill-current" aria-hidden="true" />
                  </button>
                ) : (
                  <button
                    type="submit"
                    aria-label="Send to Sage"
                    title="Send"
                    disabled={!inputValue.trim()}
                    className="relative after:absolute after:-inset-1 flex size-9 shrink-0 items-center justify-center rounded-full bg-caramel text-panel hover:bg-caramel-hi disabled:opacity-40 cursor-pointer disabled:cursor-default"
                  >
                    <ArrowUp className="size-4" aria-hidden="true" />
                  </button>
                )}
              </form>
            </div>
          </ToolSlot>
        )}
      </LandPlacesProvider>
    </MapDrawerProvider>
  );
}
