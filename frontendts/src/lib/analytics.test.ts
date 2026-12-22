import posthog, { type CaptureResult } from 'posthog-js';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { initAnalytics } from '@/lib/analytics';

/** The library itself with our settings. Nothing leaves: it hands every event, as it would be sent, to this list instead. */
function counted() {
  vi.stubEnv('VITE_POSTHOG_KEY', 'phc_test');
  const init = vi.spyOn(posthog, 'init').mockReturnValue(posthog);
  initAnalytics();
  const ours = init.mock.calls[0][1];
  init.mockRestore();
  const events: CaptureResult[] = [];
  const counter = posthog.init(
    'phc_test',
    {
      ...ours,
      api_host: 'http://127.0.0.1:9',
      capture_pageview: false,
      advanced_disable_flags: true,
      before_send: [
        ...[ours?.before_send ?? []].flat(),
        (event) => {
          if (event) events.push(event);
          return null;
        },
      ],
    },
    `test-${Math.random()}`, // the library keeps one of each name
  );
  return { counter, events };
}

afterEach(() => {
  document.body.innerHTML = '';
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

describe('what is counted', () => {
  it("does not hold the page's title, which on a map is the farm's name", () => {
    const { counter, events } = counted();
    document.title = 'Hillside farm · Ingabe';
    counter?.capture('$pageview', { title: document.title });
    counter?.capture('map_opened');
    expect(events.map((e) => e.event)).toEqual(['$pageview', 'map_opened']);
    expect(JSON.stringify(events)).not.toContain('Hillside');
  });

  it('says which button was pressed, and no name that stands on it, in its label or in its address', () => {
    const { events } = counted();
    document.body.innerHTML = `
      <section aria-label="Hillside farm" data-farm="Hillside farm">
        <button type="button">Hillside farm <span>Hillside, plot 4</span></button>
        <button type="button" aria-label="Delete Hillside farm" title="Delete Hillside farm"><svg></svg></button>
        <button type="button" data-ph-capture-attribute-button="fields">Hillside farm</button>
        <a href="mailto:ann@hillside.example">Ann of Hillside</a>
        <a href="https://maps.example/?q=&quot;Hillside&quot; Hillside" target="_blank">Hillside on the map</a>
        <a href="/api/documents/Hillside%20soil.pdf"><span>Soil report</span></a>
        <select aria-label="Photo of Hillside"><option>Hillside, north</option></select>
      </section>`;
    const pressed = [...document.querySelectorAll('button, a span, a:not(:has(span))')];
    for (const it of pressed) {
      it.addEventListener('click', (e) => e.preventDefault()); // jsdom goes nowhere
      it.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    }
    document.querySelector('select')?.dispatchEvent(new Event('change', { bubbles: true }));

    const presses = events.filter((e) => e.event === '$autocapture');
    expect(presses).toHaveLength(pressed.length + 1);
    expect(JSON.stringify(events)).not.toMatch(/hillside/i);
    // each by its place on the page, and by a name of ours where the code gives it one
    expect(new Set(presses.map((e) => e.properties.$elements_chain)).size).toBe(presses.length);
    expect(presses.map((e) => e.properties.button)).toEqual([undefined, undefined, 'fields', undefined, undefined, undefined, undefined]);
  });
});
