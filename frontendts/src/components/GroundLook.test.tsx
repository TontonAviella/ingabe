import { apiFetch } from '@mundi/ee';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FeaturePanel } from '@/components/FeaturePanel';
import { byButton, click, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);
const SHA = 'ab'.repeat(32);
const URL = `/api/layer/L1/photos/${SHA}/close-look`;
const nothing = vi.fn();
const note = {
  said: [
    { label: 'Looks like', text: 'Common bean. Vegetative, three leaves.' },
    { label: 'Claude thinks', text: 'Bean rust. Angular leaf spot is also possible.' },
    { label: 'Weeds', text: 'None seen.' },
  ],
  signs: ['Small brown spots with yellow rings (upper leaf)'],
};

function panel() {
  mount(
    <FeaturePanel
      layerName="Field photos"
      properties={{ sha256: SHA, photo_key: 'x', filename: 'leaf.jpg' }}
      photoUrl={`/api/layer/L1/photos/${SHA}`}
      photo={{ layerId: 'L1', sha256: SHA }}
      onZoom={nothing}
      onClose={nothing}
    />,
  );
}

const asked = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => String(url));

describe("Claude's close look at a phone photo", () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  // The photo of a client's land goes to Claude only when a person asks, for this photo, told where it goes.
  it('is asked for by a person, for this one photo', async () => {
    let started = false;
    fetchMock.mockImplementation(async (_, init) => {
      started ||= init?.method === 'POST';
      return new Response(JSON.stringify({ state: started ? 'working' : 'none', note: null }), { status: 200 });
    });
    panel();
    await vi.waitFor(() => expect(byButton('Take a close look')).not.toBeNull());
    expect(document.body.textContent).toContain(
      'Sends this photo, its date and roughly where it was taken to Claude, an AI model outside Ingabe.',
    );
    expect(asked()).toEqual([]);
    click(byButton('Take a close look') as HTMLButtonElement);
    await vi.waitFor(() => expect(document.body.textContent).toContain('is on its way'));
    expect(asked()).toEqual([URL]);
  });

  // Measured 2026-12-22 on 130 bean-leaf photos: the disease it named right on 64 of 66 sick leaves.
  it('shows the crop, what Claude thinks and the signs to check, and says how far it was measured', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ state: 'ready', note }), { status: 200 }));
    panel();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Looks like: Common bean'));
    const text = document.body.textContent ?? '';
    expect(text).toContain('Claude thinks: Bean rust. Angular leaf spot is also possible.');
    expect(text).toContain('Signs to check');
    expect(text).toContain('Small brown spots with yellow rings (upper leaf)');
    expect(text).toContain('64 times of 66');
    expect(byButton('Take a close look')).toBeNull();
  });

  it('says when Claude named nothing', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ state: 'ready', note: { said: [], signs: [] } }), { status: 200 }));
    panel();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Claude named nothing it could see here.'));
  });

  // A look that failed turned quietly back into the button.
  it('says when a look gave no answer, and offers it again', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ state: 'failed', note: null }), { status: 200 }));
    panel();
    await vi.waitFor(() => expect(document.body.textContent).toContain('The close look did not work this time.'));
    expect(byButton('Take a close look')).not.toBeNull();
  });

  it('says when the day is spent, and shows nothing where no look is offered', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ state: 'spent', note: null }), { status: 200 }));
    panel();
    await vi.waitFor(() => expect(document.body.textContent).toContain('for today'));
    expect(byButton('Take a close look')).toBeNull();
    unmountAll();
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: 'switched off' }), { status: 404 }));
    panel();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(byButton('Take a close look')).toBeNull();
    expect(document.body.textContent).not.toContain('Claude');
  });
});
