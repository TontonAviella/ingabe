import posthog, { type CaptureResult } from 'posthog-js';

type AnalyticsValue = string | number | boolean | null | undefined;
type AnalyticsProperties = Record<string, AnalyticsValue>;

const analyticsEnabled = () => typeof window !== 'undefined' && Boolean(import.meta.env.VITE_POSTHOG_KEY);

const cleanProperties = (properties: AnalyticsProperties): Record<string, string | number | boolean | null> => {
  const cleaned: Record<string, string | number | boolean | null> = {};
  for (const [key, value] of Object.entries(properties)) {
    if (value !== undefined) cleaned[key] = value;
  }
  return cleaned;
};

const getErrorMessage = (error: unknown): string => {
  if (error instanceof Error) return error.message;
  if (typeof error === 'string') return error;
  return '';
};

/** A link's address can be a name too (mailto:…, a document's file), and the library sends it whatever else is masked. */
const withoutAddresses = (event: CaptureResult | null): CaptureResult | null => {
  if (!event) return event;
  const { properties } = event;
  delete properties.$external_click_url;
  for (const element of properties.$elements ?? []) delete element.attr__href;
  // the same as one text: a:attr__href="mailto:…"href="mailto:…"nth-child="1"…, with \" for a quote inside
  if (properties.$elements_chain) {
    properties.$elements_chain = properties.$elements_chain.replace(/(attr__)?href="(\\.|[^"\\])*"/g, '');
  }
  return event;
};

export const initAnalytics = () => {
  const posthogKey = import.meta.env.VITE_POSTHOG_KEY;
  if (!posthogKey) return;

  // PostHog only counts usage here: nothing of it may appear on screen. Its toolbar, once opened from the PostHog
  // site, is remembered in this browser and pops up on every visit; forget it, and load no extra PostHog scripts
  // (toolbar, surveys, chat, tours, replay), whatever is switched on in the PostHog project.
  try {
    window.localStorage.removeItem('_postHogToolbarParams');
    window.sessionStorage.removeItem('_postHogToolbarParams');
  } catch {
    // Storage blocked (private window): there is nothing remembered to forget.
  }
  posthog.init(posthogKey, {
    api_host: import.meta.env.VITE_POSTHOG_HOST || 'https://us.i.posthog.com',
    autocapture: true,
    capture_pageview: true,
    capture_pageleave: true,
    // Names people gave (a farm, a plot, a layer, a person) stay here. Most of them stand on buttons or in their labels, so no
    // word and no attribute of what is pressed is sent, only its kind and its place on the page. To tell a button by name
    // in the statistics, give it one of ours: data-ph-capture-attribute-button="fields".
    mask_all_text: true,
    mask_all_element_attributes: true,
    before_send: withoutAddresses,
    property_denylist: ['title'], // the page's title, which on a map is the farm's name
    persistence: 'localStorage+cookie',
    disable_external_dependency_loading: true,
    disable_surveys: true,
    disable_conversations: true,
    disable_product_tours: true,
    disable_web_experiments: true,
    disable_session_recording: true,
  });
};

export const track = (event: string, properties: AnalyticsProperties = {}) => {
  if (!analyticsEnabled()) return;

  try {
    posthog.capture(event, cleanProperties(properties));
  } catch (error) {
    if (import.meta.env.DEV) {
      console.warn('[analytics] capture failed', event, error);
    }
  }
};

export const httpStatusFromError = (error: unknown): number | null => {
  const status = (error as { status?: unknown })?.status;
  // 0 is "no answer at all" (lib/mapLoadError.ts), not a status: it is sorted by its words below
  if (typeof status === 'number' && status !== 0) return status;
  if (status === 0) return null;

  // the app's own plain lines carry the status as "error 500" or "(502)"
  const message = getErrorMessage(error);
  const match = message.match(/\b(?:HTTP|status|error)\s*(\d{3})\b|\((\d{3})\)/i);
  return match ? Number.parseInt(match[1] ?? match[2], 10) : null;
};

export const classifyError = (error: unknown): string => {
  const status = httpStatusFromError(error);
  if (status !== null) return `http_${status}`;

  const message = getErrorMessage(error).toLowerCase();
  if (!message) return 'unknown';
  if (message.includes('token') || message.includes('unauthorized') || message.includes('session expired')) return 'auth';
  if (message.includes('timeout') || message.includes('timed out') || message.includes('took too long')) return 'timeout';
  if (message.includes('network') || message.includes('failed to fetch') || message.includes('no connection')) return 'network';
  if (message.includes('raster')) return 'raster';
  if (message.includes('postgis') || message.includes('.mvt')) return 'vector_tile';
  if (message.includes('s3') || message.includes('upload')) return 'upload';
  return 'application';
};

export const trackError = (event: string, error: unknown, properties: AnalyticsProperties = {}) => {
  const message = getErrorMessage(error);
  track(event, {
    ...properties,
    error_class: classifyError(error),
    http_status: httpStatusFromError(error),
    error_message_length: message.length,
  });
};

export const trackDuration = (event: string, startedAtMs: number, properties: AnalyticsProperties = {}) => {
  track(event, {
    ...properties,
    duration_ms: Math.max(0, Math.round(Date.now() - startedAtMs)),
  });
};

export const createAnalyticsTurnId = (): string => {
  const randomId =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  return `turn_${randomId}`.slice(0, 80);
};

const fileExtension = (name: string): string => {
  const parts = name.split('.');
  if (parts.length < 2) return 'none';
  return parts[parts.length - 1].toLowerCase().slice(0, 24) || 'none';
};

const sizeBucket = (bytes: number): string => {
  const mib = bytes / (1024 * 1024);
  if (mib < 10) return '<10MiB';
  if (mib < 100) return '10-100MiB';
  if (mib < 512) return '100-512MiB';
  if (mib < 1024) return '512MiB-1GiB';
  if (mib < 5 * 1024) return '1-5GiB';
  return '>=5GiB';
};

export const fileAnalytics = (file: File): AnalyticsProperties => ({
  file_extension: fileExtension(file.name),
  file_mime_type: file.type || 'unknown',
  file_size_bytes: file.size,
  file_size_bucket: sizeBucket(file.size),
});
