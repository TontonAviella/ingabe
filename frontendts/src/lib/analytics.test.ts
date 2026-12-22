import posthog, { type CaptureResult } from 'posthog-js';
import { afterEach, expect, it, vi } from 'vitest';
import { initAnalytics } from '@/lib/analytics';

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

it("does not send the page's title, which on a map is the farm's name", () => {
  vi.stubEnv('VITE_POSTHOG_KEY', 'phc_test');
  const init = vi.spyOn(posthog, 'init').mockReturnValue(posthog);
  initAnalytics();
  const ours = init.mock.calls[0][1];
  init.mockRestore();
  // the library itself with our settings, and nothing leaves: every event ends in before_send
  const events: (CaptureResult | null)[] = [];
  const counter = posthog.init(
    'phc_test',
    {
      ...ours,
      api_host: 'http://127.0.0.1:9',
      advanced_disable_flags: true,
      before_send: (event) => {
        events.push(event);
        return null;
      },
    },
    'title-test',
  );
  document.title = 'Hillside farm · Ingabe';
  counter?.capture('$pageview', { title: document.title });
  counter?.capture('map_opened');
  expect(events.map((e) => e?.event)).toEqual(['$pageview', 'map_opened']);
  expect(JSON.stringify(events)).not.toContain('Hillside');
});
