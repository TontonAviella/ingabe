import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Accept } from 'react-dropzone';
import { useDropzone } from 'react-dropzone';
import { useNavigate, useParams } from 'react-router-dom';
import useWebSocket from 'react-use-websocket';
import { usePageTitle } from '@/hooks/usePageTitle';
import { drawerPadding } from './MapDrawer';
import MapLibreMap from './MapLibreMap';
import type { TakenHere } from './TakePhoto';
import 'maplibre-gl/dist/maplibre-gl.css';
import { apiFetch, fetchMaybeAuth, useIsReady, useIsSignedOut, useNoAnswer } from '@mundi/ee';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Map as MLMap } from 'maplibre-gl';
import { toast } from 'sonner';
import { signInUrl } from '@/components/auth/WorkOSSession';
import { NoAnswerYet } from '@/components/NoAnswerYet';
import { type LandChoice, useHiddenLayers } from '@/hooks/useHiddenLayers';
import { useLandFigures } from '@/hooks/useLandFigures';
import { CHAT_CONNECTION_TOAST, chatFailed, chatShouldConnect } from '@/lib/chatConnection';
import { MayEdit } from '@/lib/mayEdit';
import { photoSetName, photoSetProblem, photoSetZip, splitPhotoSet } from '@/lib/photoSet';
import { type Writing, withMessage, withPiece } from '@/lib/sageLine';
import { serverIsAway } from '@/lib/serverAway';
import { serverError } from '@/lib/serverError';
import { MOST_ZOOM } from '@/lib/showOutline';
import { UPLOADS_TOAST, uploadLine } from '@/lib/uploadLine';
import { createTurns, sendPiece, stoppedWaiting, waitForOutcome } from '@/lib/uploadTransfer';
import { fileAnalytics, track, trackDuration, trackError } from '../lib/analytics';
import type { ErrorEntry, UploadingFile } from '../lib/frontend-types';
import { decodeGeoJsonLayerData, geoJsonFeatureCount } from '../lib/geojsonTransport';
import { parseMapResponse } from '../lib/mapResponse';
import { getProjectViewLoadState, shouldRetryProjectQuery } from '../lib/projectViewLoadState';
import { addSageGeoJsonLayer } from '../lib/sageGeoJsonLayer';
import type {
  AnswerCard,
  AnswerPiece,
  Conversation,
  EphemeralAction,
  GeoJsonLayerUpdate,
  MapProject,
  MapTreeResponse,
  SanitizedMessage,
  TileLayerUpdate,
} from '../lib/types';
import { usePersistedState } from '../lib/usePersistedState';

type UploadResponse = {
  name: string;
  dag_child_map_id?: string;
  id?: string;
  type?: string;
  conversation_id?: number | null;
};

/** The chat socket closes with this when the sign-in needs refreshing first (src/dependencies/session.py). */
const WS_SESSION_REFRESH_NEEDED = 4401;

const DROPZONE_ACCEPT: Accept = {
  'application/geo+json': ['.geojson', '.json'],
  'application/vnd.google-earth.kml+xml': ['.kml'],
  'application/vnd.google-earth.kmz': ['.kmz'],
  'image/tiff': ['.tif', '.tiff'],
  'image/jpeg': ['.jpg', '.jpeg'],
  'image/png': ['.png'],
  'image/heic': ['.heic'],
  'image/heif': ['.heif'],
  'application/geopackage+sqlite3': ['.gpkg'],
  'application/octet-stream': ['.fgb', '.dem'],
  'application/zip': ['.zip'],
  'application/vnd.las': ['.las'],
  'application/las+zip': ['.laz'],
  'text/csv': ['.csv'],
};

interface FileToAdd {
  file: File;
  fileId: string;
  photos?: File[];
  takenHere?: TakenHere[];
}

export default function ProjectView() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const { projectId, versionIdParam } = useParams();

  if (!projectId) {
    throw new Error('No project ID');
  }

  // Gate all queries on sign-in readiness to prevent premature 401s
  const isReady = useIsReady();
  const isSignedOut = useIsSignedOut();
  const noAnswer = useNoAnswer();

  // handle a single store of project<->map<->conversation data
  const {
    data: project,
    error: projectError,
    failureReason: projectTrouble,
  } = useQuery({
    queryKey: ['project', projectId],
    queryFn: async () => {
      const res = await fetchMaybeAuth(`/api/projects/${projectId}`);
      if (res.status === 404) {
        // Either not found or not shared; surface cleanly
        throw new Error('Project not found');
      }
      if (!res.ok) {
        throw await serverError(res);
      }
      return (await res.json()) as MapProject;
    },
    enabled: isReady,
    retry: shouldRetryProjectQuery,
    refetchInterval: false,
  });

  const [conversationId, setConversationId] = usePersistedState<number | null>('conversationId', [projectId], null);
  const fetchConversations = async () => {
    const res = await apiFetch(`/api/conversations?project_id=${projectId}`);
    if (!res.ok) throw await serverError(res);
    return (await res.json()) as Conversation[];
  };
  const { data: conversations, isError: conversationsError } = useQuery({
    queryKey: ['project', projectId, 'conversations'],
    queryFn: fetchConversations,
    enabled: isReady && !!project,
    // Sage names a chat a few seconds after its first answer: look again while a recent chat is still unnamed.
    refetchInterval: (query) =>
      (query.state.data ?? []).some((c) => c.title === 'title pending' && Date.now() - new Date(c.updated_at).getTime() < 10 * 60 * 1000)
        ? 5000
        : false,
  });
  const conversationsEnabled = !conversationsError;
  const effectiveConversationId = conversationsEnabled ? conversationId : null;

  const versionId = versionIdParam || (project?.maps && project.maps.length > 0 ? project.maps[project.maps.length - 1] : null);

  // When we need to trigger a refresh
  const invalidateMapData = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ['project', projectId, 'map', versionId] });
  }, [queryClient, projectId, versionId]);

  // Function to update project data (invalidate project queries)
  const invalidateProjectData = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ['project', projectId] });
  }, [queryClient, projectId]);

  const {
    error: mapError,
    data: mapData,
    failureReason: mapTrouble,
  } = useQuery({
    queryKey: ['project', projectId, 'map', versionId],
    queryFn: async () => {
      const res = await apiFetch(`/api/maps/${versionId}`);
      return parseMapResponse(res);
    },
    // prevent map (query parameter) refreshing this
    refetchOnMount: false,
    enabled: isReady && !!project && !!versionId,
  });

  const { data: mapTree } = useQuery({
    queryKey: ['project', projectId, 'map', versionId, 'tree', effectiveConversationId],
    queryFn: async () => {
      const res = await apiFetch(
        `/api/maps/${versionId}/tree${effectiveConversationId ? `?conversation_id=${effectiveConversationId}` : ''}`,
      );
      if (!res.ok) throw await serverError(res);
      return (await res.json()) as MapTreeResponse;
    },
    enabled: isReady && !!project && !!versionId,
    placeholderData: (previousData, previousQuery) => {
      if (!previousData) return undefined;
      // the same chat on a new version of the map (Sage added a layer): what was said stays on the screen
      if (previousQuery?.queryKey.at(-1) === effectiveConversationId) return previousData;
      // mapTree being null/undefined makes the version visualization flicker, so
      // delete the conversation-related stuff from the tree, and use that as our
      // placeholder
      return {
        ...previousData,
        tree: previousData.tree.map((node) => ({
          ...node,
          messages: [], // conversation messages
        })),
      };
    },
  });

  // tracking ephemeral state, where reloading the page will reset
  const [errors, setErrors] = useState<ErrorEntry[]>([]);
  const [activeActions, setActiveActions] = useState<EphemeralAction[]>([]);
  const steps = useMemo(() => activeActions.filter((a) => a.conversation_id === conversationId), [activeActions, conversationId]);
  const [writing, setWriting] = useState<Writing | null>(null); // the answer as Sage writes it
  const heard = useRef<MessageEvent | null>(null); // the last thing heard on the chat's line
  const lineWasOpen = useRef(false);
  const mapRef = useRef<MLMap | null>(null);
  const processedBoundsActionIds = useRef<Set<string>>(new Set());
  // Sage-created tile/geojson layers. Held in a ref so StyleBridge can replay
  // them after setStyle() wipes the map (basemap switch, style.json refetch).
  // No UI consumer reads this list, so a ref avoids needless re-renders.
  const [cardAsked, setCardAsked] = useState<AnswerCard | null>(null);
  const [parcelShown, setParcelShown] = useState<{ upi: string } | null>(null); // the registered parcel that Sage opens now
  const showLandRef = useRef<LandChoice['show'] | null>(null); // for the socket's handler, which is set up before the layers are known
  const ephemeralLayersRef = useRef<Array<TileLayerUpdate | GeoJsonLayerUpdate>>([]);

  const replayEphemeralLayers = useCallback(() => {
    const map = mapRef.current;
    if (!map) return;
    for (const layer of ephemeralLayersRef.current) {
      try {
        if ('tiles' in layer) {
          const tl = layer;
          if (map.getSource(tl.source_id)) continue;
          map.addSource(tl.source_id, {
            type: 'raster',
            tiles: tl.tiles,
            tileSize: tl.tileSize || 256,
            maxzoom: tl.maxzoom || 14,
            bounds: tl.bounds,
          });
          map.addLayer({
            id: tl.source_id,
            type: 'raster',
            source: tl.source_id,
            paint: { 'raster-opacity': 0.85 },
          });
        } else {
          const gl = layer;
          if (map.getSource(gl.source_id)) continue;
          let geojsonData: unknown;
          try {
            geojsonData = decodeGeoJsonLayerData(gl);
          } catch (err) {
            trackError('sage_geojson_layer_replay_decode_failed', err instanceof Error ? err.message : String(err), {
              project_id: projectId,
              source_id: gl.source_id,
              encoding: gl.geojson_encoding || 'unknown',
            });
            continue;
          }
          addSageGeoJsonLayer(map, gl, geojsonData);
        }
      } catch (e) {
        console.error('Failed to replay ephemeral layer', layer.source_id, e);
      }
    }
  }, [projectId]);

  // Helper function to add a new error
  const addError = useCallback(
    (message: string, shouldOverrideMessages: boolean = false, sourceId?: string) => {
      setErrors((prevErrors) => {
        // if it already exists, bail out
        if (prevErrors.some((err) => err.message === message)) return prevErrors;

        const newError: ErrorEntry = {
          id: Date.now().toString() + Math.random().toString(36).substr(2, 9),
          message,
          timestamp: new Date(),
          shouldOverrideMessages,
          sourceId,
        };

        console.error(message);
        trackError('ui_error_shown', message, {
          project_id: projectId,
          map_id: versionId ?? null,
          source_id: sourceId,
          override_messages: shouldOverrideMessages,
        });
        if (!shouldOverrideMessages) toast.error(message);

        // schedule the auto-dismiss
        setTimeout(() => {
          setErrors((current) => current.filter((e) => e.id !== newError.id));
        }, 30000);

        return [...prevErrors, newError];
      });
    },
    [projectId, versionId],
  );

  // Helper function to dismiss a specific error
  const dismissError = useCallback((errorId: string) => {
    setErrors((prevErrors) => prevErrors.filter((error) => error.id !== errorId));
  }, []);

  const allowedExtensions = useMemo(() => {
    const exts: string[] = [];
    for (const key in DROPZONE_ACCEPT) {
      const arr = DROPZONE_ACCEPT[key as keyof typeof DROPZONE_ACCEPT];
      if (Array.isArray(arr)) exts.push(...arr);
    }
    return Array.from(new Set(exts));
  }, []);

  // Add state for tracking uploading files
  const [uploadingFiles, setUploadingFiles] = useState<UploadingFile[]>([]);
  const uploadStartedAtRef = useRef<Map<string, number>>(new Map());
  // Files upload one after the other, each adding its layer to the map version the one before it made.
  const uploadTurnsRef = useRef(createTurns());
  const newestVersionRef = useRef(versionId);
  useEffect(() => {
    newestVersionRef.current = versionId;
  }, [versionId]);
  const isUploading = uploadingFiles.some((f) => f.status === 'uploading');
  useEffect(() => {
    if (!isUploading) return;
    const askFirst = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener('beforeunload', askFirst);
    return () => window.removeEventListener('beforeunload', askFirst);
  }, [isUploading]);
  const uploadsSaid = uploadLine(uploadingFiles);
  useEffect(() => {
    if (!uploadsSaid) return;
    toast.loading(uploadsSaid, {
      id: UPLOADS_TOAST,
      duration: Number.POSITIVE_INFINITY,
      style: { width: 'min(356px, calc(100vw - 92px))' }, // it may stand for minutes: on a phone beside the zoom buttons, not over them
    });
  }, [uploadsSaid]);
  useEffect(() => {
    if (!isUploading) return;
    return () => void toast.dismiss(UPLOADS_TOAST);
  }, [isUploading]);

  const updateUploadFile = useCallback((fileId: string, patch: Partial<UploadingFile>) => {
    setUploadingFiles((prev) => prev.map((f) => (f.id === fileId ? { ...f, ...patch } : f)));
  }, []);

  const waitForRasterRenderReady = useCallback(
    async (layerId: string, fileId: string) => {
      const startedAt = Date.now();
      const timeoutMs = 15 * 60 * 1000;
      let lastPhase = '';
      let lastProgress = 98;

      while (Date.now() - startedAt < timeoutMs) {
        const res = await fetchMaybeAuth(`/api/layer/${layerId}/render-status`).catch(() => null); // a missed answer is asked again
        if (res?.ok) {
          const status = (await res.json()) as {
            ready?: boolean;
            status?: string;
            detail?: string;
            progress?: number;
            optimized_ready?: boolean;
          };
          if (status.ready) {
            trackDuration('raster_render_ready', startedAt, {
              project_id: projectId,
              map_id: versionId ?? null,
              layer_id: layerId,
              file_id: fileId,
              render_status: status.status,
              optimized_ready: status.optimized_ready ?? null,
            });
            if (status.status === 'ready_raw') {
              updateUploadFile(fileId, {
                progress: 99,
                phase: status.detail || 'Raw raster tiles ready; optimizing in background',
              });
            }
            return;
          }

          if (status.status === 'cog_failed') {
            const error = new Error(status.detail || 'Raster tile optimization failed');
            trackError('raster_render_failed', error, {
              project_id: projectId,
              map_id: versionId ?? null,
              layer_id: layerId,
              file_id: fileId,
              render_status: status.status,
            });
            throw error;
          }

          const elapsedSeconds = Math.floor((Date.now() - startedAt) / 1000);
          const elapsedLabel = elapsedSeconds >= 60 ? ` (${Math.floor(elapsedSeconds / 60)} min)` : '';
          const basePhase = status.detail || (status.status === 'pending_cog' ? 'Optimizing raster tiles' : 'Preparing raster');
          const phase = `${basePhase}${elapsedLabel}`;
          const progress =
            typeof status.progress === 'number' ? Math.max(98, Math.min(99, Math.round(status.progress))) : elapsedSeconds >= 120 ? 99 : 98;
          if (phase !== lastPhase || progress !== lastProgress) {
            lastPhase = phase;
            lastProgress = progress;
            updateUploadFile(fileId, { progress, phase });
          }
        }

        await new Promise((resolve) => setTimeout(resolve, 2000));
      }

      updateUploadFile(fileId, {
        progress: 99,
        phase: 'Layer added; optimized tiles continue in background',
      });
      trackDuration('raster_render_wait_timeout', startedAt, {
        project_id: projectId,
        map_id: versionId ?? null,
        layer_id: layerId,
        file_id: fileId,
      });
    },
    [projectId, updateUploadFile, versionId],
  );

  // WebSocket using react-use-websocket
  const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';

  // With WorkOS the session cookie comes with the WebSocket handshake; without
  // a sign-in provider the backend's MUNDI_AUTH_MODE decides. No token in the URL.
  const wsUrl = useMemo(() => {
    if (!conversationId) return null;
    return `${wsProtocol}//${window.location.host}/api/maps/ws/${conversationId}/messages/updates`;
  }, [conversationId, wsProtocol]);

  // Track page visibility and allow socket to remain open for 10 minutes after hidden
  const WS_REMAIN_OPEN_FOR_MS = 10 * 60 * 1000; // 10 minutes
  const [isTabVisible, setIsTabVisible] = useState<boolean>(document.visibilityState === 'visible');
  const [hiddenTimeoutExpired, setHiddenTimeoutExpired] = useState<boolean>(false);
  const hiddenTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        setIsTabVisible(true);
        setHiddenTimeoutExpired(false);
        if (hiddenTimerRef.current !== null) {
          clearTimeout(hiddenTimerRef.current);
          hiddenTimerRef.current = null;
        }
      } else {
        setIsTabVisible(false);
        hiddenTimerRef.current = window.setTimeout(() => {
          setHiddenTimeoutExpired(true);
          hiddenTimerRef.current = null;
        }, WS_REMAIN_OPEN_FOR_MS);
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      if (hiddenTimerRef.current !== null) {
        clearTimeout(hiddenTimerRef.current);
      }
    };
  }, []);

  // WebSocket using react-use-websocket - only connect when in a conversation
  const shouldConnect = chatShouldConnect({ conversationId, isReady, isSignedOut, isTabVisible, hiddenTimeoutExpired });
  const backoffMs = [30, 1_000, 5_000, 15_000, 50_000];
  const { lastMessage, readyState } = useWebSocket(
    wsUrl,
    {
      // One notice that updates in place while retrying, gone once the chat is back (they used to stack).
      onError: () => {
        if (conversationId === null) return;
        void chatFailed({
          id: conversationId,
          known: conversations,
          askWhichThereAre: fetchConversations,
          forget: (gone) => setConversationId((open) => (open === gone ? null : open)),
        });
      },
      // First the line, then the conversation: what was said before the line was open is in it, and what comes after is heard. A line
      // that comes back, or the one of another chat, may have missed a new layer as well.
      onOpen: () => {
        toast.dismiss(CHAT_CONNECTION_TOAST);
        setActiveActions([]);
        setWriting(null);
        void queryClient.invalidateQueries({
          queryKey: ['project', projectId, 'map', ...(lineWasOpen.current ? [] : [versionId, 'tree'])],
        });
        if (lineWasOpen.current) void queryClient.invalidateQueries({ queryKey: ['mapStyle'] });
        lineWasOpen.current = true;
      },
      // The handshake cannot refresh the sign-in (it could not send the new cookie back).
      // A normal request does; the reconnect that follows carries the refreshed cookie,
      // and a 401 there sends the user to sign in as usual.
      onClose: (event) => {
        if (event.code === WS_SESSION_REFRESH_NEEDED) void apiFetch('/api/auth/me');
      },
      shouldReconnect: () => true,
      reconnectAttempts: 2880, // 24 hours of continuous work, at 30 seconds each = 2,880
      reconnectInterval: (attempt) => backoffMs[Math.min(attempt, backoffMs.length - 1)],
    },
    shouldConnect,
  );

  // Process incoming messages
  useEffect(() => {
    if (lastMessage && heard.current !== lastMessage) {
      heard.current = lastMessage; // once: this effect runs again when the map changes
      try {
        const update: any = JSON.parse(lastMessage.data);

        // Check if this is a satellite imagery update (global broadcast)
        if (update && typeof update === 'object' && update.type === 'satellite_update') {
          // Bust cache on all satellite tile sources by appending a timestamp
          const map = mapRef.current;
          if (map) {
            const style = map.getStyle();
            if (style?.sources) {
              for (const [sourceId, source] of Object.entries(style.sources)) {
                if (sourceId.startsWith('satellite-source-') && source.type === 'raster') {
                  const rasterSource = map.getSource(sourceId);
                  if (rasterSource && 'setTiles' in rasterSource) {
                    const tiles = (source as any).tiles as string[] | undefined;
                    if (tiles?.length) {
                      const bustParam = `_t=${Date.now()}`;
                      const newTiles = tiles.map((t: string) => {
                        const sep = t.includes('?') ? '&' : '?';
                        // Remove any existing _t param
                        const cleaned = t.replace(/[&?]_t=\d+/, '');
                        return `${cleaned}${sep}${bustParam}`;
                      });
                      (rasterSource as any).setTiles(newTiles);
                    }
                  }
                }
              }
            }
          }
          toast.success('New satellite picture on the map');
          return;
        }

        // Handle streaming tokens from Sage
        if (update && typeof update === 'object' && 'streaming' in update && update.streaming === true) {
          const piece = update as AnswerPiece;
          if (!piece.done) setWriting((sofar) => withPiece(sofar, piece)); // when it is done, the saved answer takes its place
          return;
        }

        // Check if this is an ephemeral action
        if (update && typeof update === 'object' && 'ephemeral' in update && update.ephemeral === true) {
          const action = update as EphemeralAction;

          // Check if this is an error notification
          if (action.error_message) {
            setWriting(null);
            trackError('sage_action_failed', action.error_message, {
              project_id: projectId,
              map_id: action.map_id,
              action_id: action.action_id,
              layer_id: action.layer_id,
            });
            addError(action.error_message, true);
            return;
          }

          // Handle bounds zooming only when action becomes active (not on completion)
          if (action.bounds && action.bounds.length === 4 && mapRef.current && action.status === 'active') {
            // Check if we've already processed this action
            if (processedBoundsActionIds.current.has(action.action_id)) {
              return;
            }
            processedBoundsActionIds.current.add(action.action_id);
            // Zoom to new bounds
            const [west, south, east, north] = action.bounds;
            mapRef.current.fitBounds(
              [
                [west, south],
                [east, north],
              ],
              { animate: true, padding: drawerPadding() ?? 50, maxZoom: MOST_ZOOM }, // one photo is one place: closer is a blur
            );
          }

          if (action.updates?.show_land_map && action.status === 'active')
            showLandRef.current?.(action.updates.show_land_map.photo, action.updates.show_land_map.kind, action.updates.show_land_map.day);
          // not read from the steps under way: where a step's start and its end arrive together, it never was among them (2027-01-02)
          if (action.updates?.show_parcel && action.status === 'active') setParcelShown({ upi: action.updates.show_parcel });

          if (action.updates?.add_tile_layer && mapRef.current) {
            const tl = action.updates.add_tile_layer;
            const map = mapRef.current;
            if (!map.getSource(tl.source_id)) {
              map.addSource(tl.source_id, {
                type: 'raster',
                tiles: tl.tiles,
                tileSize: tl.tileSize || 256,
                maxzoom: tl.maxzoom || 14,
                bounds: tl.bounds,
              });
              map.addLayer({
                id: tl.source_id,
                type: 'raster',
                source: tl.source_id,
                paint: { 'raster-opacity': 0.85 },
              });
              if (!ephemeralLayersRef.current.some((l) => l.source_id === tl.source_id)) {
                ephemeralLayersRef.current = [...ephemeralLayersRef.current, tl];
              }
              track('sage_tile_layer_added', {
                project_id: projectId,
                map_id: action.map_id,
                action_id: action.action_id,
                source_id: tl.source_id,
                tile_count: tl.tiles.length,
              });
            }
          }

          // Vector polygon layer from display_geojson_layer tool. Backend sends
          // inline GeoJSON + a style preset with categorical color stops (insurance
          // composite_score, ndvi-driven field health, stress zone severity, etc).
          // We render two MapLibre layers: a fill (data-driven color from stops)
          // plus a stroke outline. Both keyed off source_id so they get bundled.
          if (action.updates?.add_geojson_layer && mapRef.current) {
            const gl = action.updates.add_geojson_layer;
            const map = mapRef.current;
            // Sage counted the plants of a field: that count is a fact of the field, so the field's row and the
            // question cards are asked again and show it too (source ids of counts: src/tools/drone_photo_tools.py)
            if (gl.source_id.startsWith('plants-'))
              for (const key of ['field-taps', 'drone-cards', 'drone-card-answer']) void queryClient.invalidateQueries({ queryKey: [key] });
            if (!map.getSource(gl.source_id)) {
              let geojsonData: unknown;
              try {
                geojsonData = decodeGeoJsonLayerData(gl);
              } catch (err) {
                const message = err instanceof Error ? err.message : String(err);
                trackError('sage_geojson_layer_decode_failed', message, {
                  project_id: projectId,
                  map_id: action.map_id,
                  action_id: action.action_id,
                  source_id: gl.source_id,
                  encoding: gl.geojson_encoding || 'unknown',
                });
                toast.error(`Couldn't draw ${gl.name || 'this layer'}.`);
                return;
              }
              addSageGeoJsonLayer(map, gl, geojsonData);
              if (!ephemeralLayersRef.current.some((l) => l.source_id === gl.source_id)) {
                ephemeralLayersRef.current = [...ephemeralLayersRef.current, gl];
              }
              track('sage_geojson_layer_added', {
                project_id: projectId,
                map_id: action.map_id,
                action_id: action.action_id,
                source_id: gl.source_id,
                has_3d_extrusion: gl.style?.extrude_3d === true,
                feature_count: geoJsonFeatureCount(geojsonData),
                encoding: gl.geojson_encoding || 'identity',
                raw_size_bytes: gl.geojson_raw_size_bytes ?? null,
                transport_size_bytes: gl.geojson_transport_size_bytes ?? null,
              });
            }
          }

          if (action.status === 'active') {
            // Add to active actions
            setActiveActions((prev) => [...prev, action]);
          } else if (action.status === 'completed') {
            // Remove from active actions
            setActiveActions((prev) => prev.filter((a) => a.action_id !== action.action_id));
            track('sage_action_completed', {
              project_id: projectId,
              map_id: action.map_id,
              action_id: action.action_id,
              layer_id: action.layer_id,
              updated_style_json: action.updates?.style_json === true,
              added_tile_layer: Boolean(action.updates?.add_tile_layer),
              added_geojson_layer: Boolean(action.updates?.add_geojson_layer),
            });

            if (action.updates?.style_json) {
              invalidateMapData();
              // Also invalidate the style query directly so MapLibre picks up
              // new layer styles even if the monotonic counter hasn't changed yet.
              queryClient.invalidateQueries({ queryKey: ['mapStyle'] });
            }
          }
        } else {
          // Non-ephemeral messages are of type SanitizedMessage.
          const said = update as SanitizedMessage;
          queryClient.setQueryData<MapTreeResponse>(['project', projectId, 'map', versionId, 'tree', said.conversation_id], (tree) =>
            withMessage(tree, said),
          );
          if (said.role === 'assistant') setWriting(null); // in the same moment, so the answer never leaves the screen and is on it once
          if (said.card) setCardAsked(said.card); // the reply was read from a question card: it comes up on the photo with it
          void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'map'] }); // on every version of the map
        }
      } catch (e) {
        console.error('Error processing WebSocket message:', e);
        trackError('project_websocket_message_failed', e, {
          project_id: projectId,
          map_id: versionId ?? null,
        });
        addError('Failed to process update from server.', false);
      }
    }
  }, [lastMessage, addError, invalidateMapData, queryClient, projectId, versionId]);

  // Browsers cap parallel HTTP requests to one origin at 6. Going higher just
  // queues the extras. 6 is the right ceiling for chunked backend uploads.
  const MULTIPART_CONCURRENCY = 6;
  const RESUME_TTL_MS = 7 * 24 * 60 * 60 * 1000;

  type MultipartResumeState = {
    upload_id: string;
    s3_key: string;
    layer_id: string;
    dag_child_map_id: string;
    dag_parent_map_id: string;
    total_parts: number;
    part_size: number;
    completed_parts: { part_number: number; etag: string }[];
    filename: string;
    file_size: number;
    created_at: number;
  };

  // Stable per-file fingerprint. Hashes filename + size + lastModified + first
  // 1MB of content. Skips hashing the whole file (3 GB → minutes); first 1MB
  // + metadata is unique enough to detect "same file, same machine, same upload".
  const computeFileFingerprint = async (file: File): Promise<string> => {
    const headBuf = await file.slice(0, 1024 * 1024).arrayBuffer();
    const enc = new TextEncoder();
    const metaBuf = enc.encode(`${file.name}|${file.size}|${file.lastModified}`);
    const combined = new Uint8Array(metaBuf.length + headBuf.byteLength);
    combined.set(metaBuf, 0);
    combined.set(new Uint8Array(headBuf), metaBuf.length);
    const hashBuf = await crypto.subtle.digest('SHA-1', combined);
    return Array.from(new Uint8Array(hashBuf))
      .map((b) => b.toString(16).padStart(2, '0'))
      .join('');
  };

  const resumeKey = (pid: string, fp: string) => `mundi-multipart-resume-${pid}-${fp}`;

  const loadResumeState = (pid: string, fp: string): MultipartResumeState | null => {
    try {
      const raw = localStorage.getItem(resumeKey(pid, fp));
      if (!raw) return null;
      const state = JSON.parse(raw) as MultipartResumeState;
      if (Date.now() - state.created_at > RESUME_TTL_MS) {
        localStorage.removeItem(resumeKey(pid, fp));
        return null;
      }
      return state;
    } catch {
      return null;
    }
  };

  const saveResumeState = (pid: string, fp: string, state: MultipartResumeState): void => {
    try {
      localStorage.setItem(resumeKey(pid, fp), JSON.stringify(state));
    } catch {
      // localStorage full or disabled - non-fatal
    }
  };

  const clearResumeState = (pid: string, fp: string): void => {
    try {
      localStorage.removeItem(resumeKey(pid, fp));
    } catch {
      // ignore
    }
  };

  // One file to one layer. The backend passes 10 MB pieces to storage, so the browser never reaches MinIO itself.
  // `next` lets the following file start, once this one's layer is on the map.
  const sendFile = async (file: File, fileId: string, next: () => void, takenHere: TakenHere[] = []): Promise<UploadResponse> => {
    const fromVersion = newestVersionRef.current;
    if (!fromVersion) throw new Error('No version ID available');
    const uploadStartedAt = uploadStartedAtRef.current.get(fileId) ?? Date.now();

    track('file_upload_started', {
      project_id: projectId,
      map_id: fromVersion,
      file_id: fileId,
      upload_path: 'multipart_proxy',
      ...fileAnalytics(file),
    });

    // --- Multipart upload: parallel chunks for large files ---
    // Send the file as-is. No client-side compression, no client-side
    // transformation. Browser only reads the file off disk and sends bytes.
    // All compute (decompression, COG generation, processing) is on the
    // server where it belongs.
    const uploadFilename = file.name;
    const payload: Blob = file;
    const payloadSize = payload.size;

    // Step 1: try to resume an interrupted prior upload of this same file.
    const fingerprint = await computeFileFingerprint(file);
    const saved = loadResumeState(projectId, fingerprint);
    type InitShape = {
      upload_id: string;
      s3_key: string;
      layer_id: string;
      part_size: number;
      total_parts: number;
      dag_child_map_id: string;
      dag_parent_map_id: string;
    };
    let init: InitShape | null = null;
    const completedParts: { part_number: number; etag: string }[] = [];

    if (saved) {
      // Cross-reference localStorage with S3 (S3 is the source of truth).
      // Saved upload_id may be expired / aborted; in that case start fresh.
      const statusRes = await fetchMaybeAuth(
        `/api/maps/${saved.dag_child_map_id}/upload-multipart-status?upload_id=${encodeURIComponent(saved.upload_id)}&s3_key=${encodeURIComponent(saved.s3_key)}`,
      );
      // Not answered is not "nothing there": what was sent stays known, for the next try. 403 and 404: not there, or not ours.
      if (!statusRes.ok && statusRes.status !== 403 && statusRes.status !== 404) throw await serverError(statusRes);
      if (statusRes.ok) {
        const status = (await statusRes.json()) as {
          exists: boolean;
          parts: { part_number: number; etag: string }[];
        };
        if (status.exists && status.parts.length > 0) {
          const s3Set = new Set(status.parts.map((p) => p.part_number));
          const confirmed = saved.completed_parts.filter((p) => s3Set.has(p.part_number));
          const pct = Math.round((confirmed.length / saved.total_parts) * 100);
          track('file_upload_resume_available', {
            project_id: projectId,
            map_id: fromVersion,
            file_id: fileId,
            confirmed_parts: confirmed.length,
            total_parts: saved.total_parts,
            percent_complete: pct,
            ...fileAnalytics(file),
          });
          const ok = window.confirm(
            `${pct}% of "${saved.filename}" has already arrived. Send only the rest? Cancel sends all of it again.`,
          );
          if (ok) {
            track('file_upload_resume_selected', {
              project_id: projectId,
              map_id: fromVersion,
              file_id: fileId,
              confirmed_parts: confirmed.length,
              total_parts: saved.total_parts,
            });
            completedParts.push(...confirmed);
            init = {
              upload_id: saved.upload_id,
              s3_key: saved.s3_key,
              layer_id: saved.layer_id,
              part_size: saved.part_size,
              total_parts: saved.total_parts,
              dag_child_map_id: saved.dag_child_map_id,
              dag_parent_map_id: saved.dag_parent_map_id,
            };
          }
        }
      }
      if (!init) {
        track('file_upload_resume_declined_or_expired', {
          project_id: projectId,
          map_id: fromVersion,
          file_id: fileId,
        });
        clearResumeState(projectId, fingerprint);
      }
    }

    if (!init) {
      // Fresh init (no saved state, expired, or resume declined).
      const initRes = await fetchMaybeAuth(
        `/api/maps/${fromVersion}/upload-multipart-init?filename=${encodeURIComponent(uploadFilename)}&file_size=${payloadSize}`,
        { method: 'POST', headers: { 'Content-Type': 'application/json' } },
      );
      if (!initRes.ok) {
        const error = await serverError(initRes);
        trackError('file_upload_init_failed', error, {
          project_id: projectId,
          map_id: fromVersion,
          file_id: fileId,
          http_status: initRes.status,
          ...fileAnalytics(file),
        });
        throw error;
      }
      init = (await initRes.json()) as InitShape;
      track('file_upload_multipart_initialized', {
        project_id: projectId,
        map_id: fromVersion,
        file_id: fileId,
        layer_id: init.layer_id,
        total_parts: init.total_parts,
        part_size_bytes: init.part_size,
        ...fileAnalytics(file),
      });
    }

    const partSize = init.part_size;
    const totalParts = init.total_parts;
    // Persist initial resume state so a crash mid-upload is recoverable.
    const persistResume = () => {
      saveResumeState(projectId, fingerprint, {
        upload_id: init.upload_id,
        s3_key: init.s3_key,
        layer_id: init.layer_id,
        dag_child_map_id: init.dag_child_map_id,
        dag_parent_map_id: init.dag_parent_map_id,
        total_parts: init.total_parts,
        part_size: init.part_size,
        completed_parts: [...completedParts],
        filename: file.name,
        file_size: file.size,
        created_at: Date.now(),
      });
    };
    persistResume();

    // Track bytes-in-flight per part so the bar reflects ALL streams,
    // not just completed parts. High-water mark prevents the bar from
    // ever moving backward when a part fails and resets to 0.
    const inFlightBytes = new Map<number, number>();
    // Resumed parts count as already-completed bytes. Last part may be smaller.
    let completedBytes = Math.min(payloadSize, completedParts.length * partSize);
    let highWaterPercent = 0;

    // XHR progress events fire 30-60 times/sec across 6 streams. Re-rendering
    // React on every event burns the laptop's CPU for no visual benefit.
    // Only update state when the displayed percentage actually changes.
    let lastDisplayedPercent = -1;
    const updateProgress = () => {
      let inFlight = 0;
      for (const v of inFlightBytes.values()) inFlight += v;
      const totalUploaded = completedBytes + inFlight;
      const raw = Math.min(90, Math.round((totalUploaded / payloadSize) * 90));
      if (raw > highWaterPercent) highWaterPercent = raw;
      if (highWaterPercent === lastDisplayedPercent) return;
      lastDisplayedPercent = highWaterPercent;
      updateUploadFile(fileId, { progress: highWaterPercent, phase: 'Uploading bytes' });
    };

    const uploadPart = async (partNum: number): Promise<void> => {
      const start = (partNum - 1) * partSize;
      const end = Math.min(start + partSize, payloadSize);
      const partUrl =
        `/api/maps/${init.dag_child_map_id}/upload-multipart-part` +
        `?upload_id=${encodeURIComponent(init.upload_id)}` +
        `&s3_key=${encodeURIComponent(init.s3_key)}` +
        `&part_number=${partNum}`;
      const answer = await sendPiece(partUrl, payload.slice(start, end), (bytes) => {
        inFlightBytes.set(partNum, bytes);
        updateProgress();
      });
      const { etag } = JSON.parse(answer || '{}') as { etag?: string };
      if (!etag) throw new Error('The server did not confirm a part of the file. Add it again to carry on.');
      completedParts.push({ part_number: partNum, etag });
      inFlightBytes.delete(partNum);
      completedBytes += end - start;
      updateProgress();
      // Persist after each successful part so a crash leaves us
      // recoverable from this exact point.
      persistResume();
    };

    // Workers pull from a shared queue → true bounded concurrency.
    // Skip parts already confirmed by S3 (resumed uploads).
    const completedSet = new Set(completedParts.map((p) => p.part_number));
    const queue = Array.from({ length: totalParts }, (_, i) => i + 1).filter((pn) => !completedSet.has(pn));
    // Initial paint: show resumed % immediately so user sees "Resumed at 67%"
    // not "0% then jumps".
    updateProgress();
    const worker = async (): Promise<void> => {
      while (queue.length > 0) {
        const pn = queue.shift();
        if (pn === undefined) return;
        await uploadPart(pn).catch((e) => {
          queue.length = 0; // the file has stopped: the others send no more of it
          throw e;
        });
      }
    };
    const workerCount = Math.min(MULTIPART_CONCURRENCY, queue.length || 1);
    const byteUploadStartedAt = Date.now();
    await Promise.all(Array.from({ length: workerCount }, () => worker()));
    trackDuration('file_upload_bytes_sent', byteUploadStartedAt, {
      project_id: projectId,
      map_id: fromVersion,
      file_id: fileId,
      layer_id: init.layer_id,
      worker_count: workerCount,
      total_parts: totalParts,
      skipped_parts: completedSet.size,
      ...fileAnalytics(file),
    });

    updateUploadFile(fileId, { progress: 92, phase: 'Assembling uploaded parts' });

    // Complete multipart upload (assembles parts in S3). Send the upload
    // filename — backend strips .gz and decompresses if needed.
    // Long timeout: S3 has to assemble all parts. For 60+ parts on a
    // 3 GB file this can take a couple of minutes. Default 30s aborts.
    const assembleStartedAt = Date.now();
    const assembleRes = await fetchMaybeAuth(`/api/maps/${init.dag_child_map_id}/upload-multipart-complete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: AbortSignal.timeout(10 * 60 * 1000),
      body: JSON.stringify({
        s3_key: init.s3_key,
        upload_id: init.upload_id,
        parts: completedParts,
        layer_id: init.layer_id,
        filename: uploadFilename,
        add_layer_to_map: true,
      }),
    });
    if (!assembleRes.ok) {
      const error = await serverError(assembleRes);
      trackError('file_upload_assemble_failed', error, {
        project_id: projectId,
        map_id: fromVersion,
        file_id: fileId,
        layer_id: init.layer_id,
        http_status: assembleRes.status,
      });
      throw error;
    }
    trackDuration('file_upload_assembled', assembleStartedAt, {
      project_id: projectId,
      map_id: fromVersion,
      file_id: fileId,
      layer_id: init.layer_id,
      total_parts: completedParts.length,
    });

    updateUploadFile(fileId, { progress: 95, phase: 'Preparing map layer' });

    // Process the uploaded file (same as single-PUT flow). Backend
    // strips .gz from filename and decompresses before processing.
    // Long timeout: backend downloads from S3, runs preprocessing
    // (gunzip if compressed, COG generation, raster reprojection, etc).
    // For a 3 GB file this is 5-15 minutes. Default 30s aborts.
    const processStartedAt = Date.now();
    const completeRes = await fetchMaybeAuth(`/api/maps/${init.dag_child_map_id}/upload-complete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: AbortSignal.timeout(60 * 60 * 1000),
      body: JSON.stringify({
        s3_key: init.s3_key,
        layer_id: init.layer_id,
        filename: uploadFilename,
        add_layer_to_map: true,
        conversation_id: conversationId,
        taken_here: takenHere,
      }),
    }).catch(() => null);
    let completePayload: UploadResponse;
    if (!completeRes || stoppedWaiting(completeRes.status)) {
      // The request was cut off, not the work: ask until it is done.
      const { dag_child_map_id, s3_key, layer_id } = init;
      completePayload = await waitForOutcome<UploadResponse>(() =>
        fetchMaybeAuth(
          `/api/maps/${dag_child_map_id}/upload-outcome?s3_key=${encodeURIComponent(s3_key)}&layer_id=${encodeURIComponent(layer_id)}`,
        ),
      );
    } else if (completeRes.ok) {
      completePayload = (await completeRes.json()) as UploadResponse;
    } else {
      const error = await serverError(completeRes);
      trackError('file_upload_processing_failed', error, {
        project_id: projectId,
        map_id: fromVersion,
        file_id: fileId,
        layer_id: init.layer_id,
        http_status: completeRes.status,
      });
      throw error;
    }
    newestVersionRef.current = completePayload.dag_child_map_id ?? newestVersionRef.current;
    next();
    trackDuration('file_upload_processed', processStartedAt, {
      project_id: projectId,
      map_id: fromVersion,
      file_id: fileId,
      layer_id: completePayload.id ?? init.layer_id,
      layer_type: completePayload.type,
      ...fileAnalytics(file),
    });
    updateUploadFile(fileId, { progress: 98, phase: 'Opening raster tiles' });

    if (completePayload?.type === 'raster' && completePayload?.id) {
      await waitForRasterRenderReady(completePayload.id, fileId);
    }

    // Successful round trip: resume state is no longer needed.
    clearResumeState(projectId, fingerprint);
    trackDuration('file_upload_ready', uploadStartedAt, {
      project_id: projectId,
      map_id: fromVersion,
      file_id: fileId,
      layer_id: completePayload.id ?? init.layer_id,
      layer_type: completePayload.type,
      path: 'multipart_proxy',
      ...fileAnalytics(file),
    });
    return completePayload;
  };

  const uploadFile = useMutation({
    retry: false,
    // Wait for the files before this one; `photos` are packed into one set first.
    mutationFn: async ({ file, fileId, photos, takenHere }: FileToAdd): Promise<UploadResponse> => {
      const leave = await uploadTurnsRef.current.take();
      try {
        if (!photos) return await sendFile(file, fileId, leave, takenHere);
        const set = await photoSetZip(photos, (share) =>
          updateUploadFile(fileId, { phase: `Reading photos, ${Math.round(share * 100)}%` }),
        ).catch(() => {
          throw new Error("A photo couldn't be read. Check that the card or drive is still connected, then add them again.");
        });
        return await sendFile(set, fileId, leave, takenHere);
      } finally {
        leave();
      }
    },
    onSuccess: (response, { fileId }) => {
      toast.success(`${response.name} added`);
      const startedAt = uploadStartedAtRef.current.get(fileId);
      if (startedAt) {
        trackDuration('file_upload_succeeded', startedAt, {
          project_id: projectId,
          map_id: versionId ?? null,
          file_id: fileId,
          layer_id: response.id ?? null,
          layer_type: response.type ?? null,
          dag_child_map_id: response.dag_child_map_id ?? null,
        });
      }
      uploadStartedAtRef.current.delete(fileId);

      // Mark as completed
      updateUploadFile(fileId, { status: 'completed', progress: 100, phase: 'Ready to render' });

      // Remove from uploading list after delay
      setTimeout(() => {
        setUploadingFiles((prev) => prev.filter((f) => f.id !== fileId));
      }, 2000);

      // Invalidate project data to refresh the project state
      queryClient.invalidateQueries({ queryKey: ['project', projectId] });

      // A drone image gets Sage's first look in this chat: open it if no chat was open.
      if (response.conversation_id && !conversationId) {
        setConversationId(response.conversation_id);
        queryClient.invalidateQueries({ queryKey: ['project', projectId, 'conversations'] });
      }

      // Navigate to the new child map if dag_child_map_id is present (to the next file's, if that is done already)
      if (response.dag_child_map_id) {
        setTimeout(() => {
          navigate(`/project/${projectId}/${newestVersionRef.current}`);
        }, 1000);
      } else {
        // Fallback: refresh the current map data
        setTimeout(() => {
          invalidateMapData();
        }, 2000);
      }
    },
    onError: (error, { file, fileId }) => {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error';
      updateUploadFile(fileId, { status: 'error', error: errorMessage });
      toast.error(`Couldn't upload ${file.name}: ${errorMessage}`);
      const startedAt = uploadStartedAtRef.current.get(fileId);
      trackError('file_upload_failed', error, {
        project_id: projectId,
        map_id: versionId ?? null,
        file_id: fileId,
        duration_ms: startedAt ? Math.max(0, Math.round(Date.now() - startedAt)) : null,
        ...fileAnalytics(file),
      });
      uploadStartedAtRef.current.delete(fileId);

      // Remove from uploading list after delay to show error state
      setTimeout(() => {
        setUploadingFiles((prev) => prev.filter((f) => f.id !== fileId));
      }, 5000);
    },
  });

  // `takenHere`: of photos taken in Ingabe just now, where the phone said each was taken
  const addFiles = useCallback(
    (acceptedFiles: File[], takenHere?: TakenHere[]) => {
      if (!versionId || acceptedFiles.length === 0) return;

      const maxFileSize = 5 * 1024 * 1024 * 1024; // 5GB in bytes
      const { photos, others } = splitPhotoSet(acceptedFiles);
      const photoProblem = photoSetProblem(photos);
      if (photoProblem) toast.error(photoProblem);

      // Filter out files that are too large
      const validFiles = others.filter((file) => {
        if (file.size > maxFileSize) {
          toast.error(`File "${file.name}" is too large. Files over 5GB aren't supported yet.`);
          track('file_upload_rejected', {
            project_id: projectId,
            map_id: versionId,
            reason: 'over_size_limit',
            ...fileAnalytics(file),
          });
          return false;
        }
        return true;
      });

      const photoSet = photos.length > 0 && !photoProblem ? new File([], photoSetName(photos)) : null;
      if (photoSet) {
        if (!takenHere) {
          toast.info(
            `${photos.length} photos will be added as one set, each shown where it was taken. For a field map, add the joined image (GeoTIFF).`,
          );
        }
        validFiles.push(photoSet);
      }
      if (validFiles.length === 0) return;

      // Create uploading file entries
      const newUploadingFiles: UploadingFile[] = validFiles.map((file) => ({
        id: `${file.name}-${Date.now()}-${Math.random().toString(36).substr(2, 9)}`,
        file,
        progress: 0,
        status: 'uploading',
        phase: 'Queued',
      }));

      // Add to uploading files state
      setUploadingFiles((prev) => [...prev, ...newUploadingFiles]);
      for (const uploadingFile of newUploadingFiles) {
        uploadStartedAtRef.current.set(uploadingFile.id, Date.now());
        track('file_upload_queued', {
          project_id: projectId,
          map_id: versionId,
          file_id: uploadingFile.id,
          ...fileAnalytics(uploadingFile.file),
        });
      }

      // Each waits for its turn
      newUploadingFiles.forEach(({ file, id }) => {
        uploadFile.mutate({ file, fileId: id, photos: file === photoSet ? photos : undefined, takenHere });
      });
    },
    [projectId, versionId, uploadFile],
  );

  const mayEdit = project?.can_edit !== false;
  usePageTitle(isSignedOut ? "You're signed out" : project?.title);
  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
    onDrop: (files) => addFiles(files),
    onDropRejected: (fileRejections) => {
      for (const rejection of fileRejections) {
        addError(`Cannot upload "${rejection.file.name}": Allowed extensions: ${allowedExtensions.join(', ')}`);
      }
    },
    noClick: true, // Prevent opening the file dialog when clicking
    noKeyboard: true, // the whole page was a stop for the Tab key, read out as its name, and Enter opened the file dialog
    accept: DROPZONE_ACCEPT,
    noDrag: !mayEdit,
  });

  const farm = (project?.industry ?? 'agriculture') === 'agriculture';
  const {
    hidden: hiddenLayerIDs,
    byPerson: layersSwitchedOff,
    toggle: toggleLayerVisibility,
    land,
  } = useHiddenLayers(mapData?.layers, farm, projectId);
  useLandFigures(mapData?.layers);
  showLandRef.current = land.show;

  // If the session is known and the user is definitively not signed in (session
  // expired or never signed in), show a sign-in prompt instead of an infinite spinner.
  if (isSignedOut) {
    return (
      <div className="flex items-center justify-center min-h-svh bg-background">
        <div className="text-center max-w-md px-6">
          <h1 className="text-xl font-medium mb-4">You're signed out</h1>
          <a
            href={signInUrl()}
            className="inline-flex items-center rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90"
          >
            Sign in
          </a>
        </div>
      </div>
    );
  }

  const loadState = getProjectViewLoadState(project, versionId, projectError, mapError, !!mapData);

  if (loadState.kind === 'error') {
    return (
      // Why it failed is in loadState.message (and the browser's error log); a person can only go back.
      <div role="alert" className="flex min-h-svh w-full flex-col items-center justify-center gap-4 bg-canvas p-6 text-center">
        <h1 className="text-xl font-medium">Couldn't open this map</h1>
        <a href="/" className="text-sm text-caramel hover:text-caramel-hi">
          Back to maps
        </a>
      </div>
    );
  }

  if (loadState.kind === 'loading') {
    return <NoAnswerYet what="Opening the map" away={noAnswer || serverIsAway(projectTrouble) || serverIsAway(mapTrouble)} />;
  }

  return (
    <MayEdit.Provider value={mayEdit}>
      <div {...getRootProps()} className={`flex grow ${isDragActive ? 'file-drag-active' : ''}`}>
        {/* Dropzone */}
        <input {...getInputProps({ 'aria-label': 'Add a photo or file' })} />

        {/* Interactive Map Section */}
        <MapLibreMap
          mapId={loadState.versionId}
          height="100%"
          project={loadState.project}
          mapData={mapData}
          mapTree={mapTree || null}
          conversationId={effectiveConversationId}
          conversations={conversations || []}
          conversationsEnabled={conversationsEnabled}
          setConversationId={setConversationId}
          readyState={readyState}
          openDropzone={open}
          addTakenPhotos={addFiles}
          uploadingFiles={uploadingFiles}
          hiddenLayerIDs={hiddenLayerIDs}
          layersSwitchedOff={layersSwitchedOff}
          toggleLayerVisibility={toggleLayerVisibility}
          land={land}
          cardAsked={cardAsked}
          askCard={setCardAsked}
          parcelShown={parcelShown}
          showParcel={setParcelShown}
          mapRef={mapRef}
          replayEphemeralLayers={replayEphemeralLayers}
          activeActions={steps}
          streamingText={writing?.chat === conversationId ? writing?.text : ''}
          addError={addError}
          dismissError={dismissError}
          errors={errors}
          invalidateProjectData={invalidateProjectData}
          invalidateMapData={invalidateMapData}
        />
      </div>
    </MayEdit.Provider>
  );
}
