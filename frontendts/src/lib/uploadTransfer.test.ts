import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createTurns, RETRY_WAITS_MS, sendPiece, UploadRefused, waitForOutcome } from './uploadTransfer';

// The parts of XMLHttpRequest the upload uses. `script` says what each request in turn does.
const noop = () => undefined;
type Step = number | 'drop' | 'stall' | 'slow';
let script: Step[];
let sent: number;

class FakeXhr {
  status = 0;
  responseText = '';
  private on: Record<string, () => void> = {};
  private onProgress: (ev: { lengthComputable: boolean; loaded: number }) => void = noop;
  upload = { addEventListener: (_: string, f: typeof this.onProgress) => (this.onProgress = f) };
  addEventListener(name: string, f: () => void) {
    this.on[name] = f;
  }
  open = noop;
  setRequestHeader = noop;
  abort() {
    this.on.abort();
  }
  send() {
    sent++;
    const step = script.shift() ?? 200;
    const answer = (status: number) => {
      this.status = status;
      this.responseText = `answer ${status}`;
      this.on.load();
    };
    if (step === 'drop') setTimeout(() => this.on.error(), 10);
    else if (step === 'slow') {
      // One step a minute for 40 minutes: slow, but always moving.
      for (let m = 1; m <= 40; m++) setTimeout(() => this.onProgress({ lengthComputable: true, loaded: m }), m * 60_000);
      setTimeout(() => answer(200), 40 * 60_000 + 10);
    } else if (step !== 'stall') setTimeout(() => answer(step), 10);
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('XMLHttpRequest', FakeXhr);
  script = [];
  sent = 0;
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function outcome(work: Promise<string>) {
  const settled = work.then(
    (value) => ({ value }),
    (error: Error) => ({ error }),
  );
  await vi.runAllTimersAsync();
  return settled as Promise<{ value?: string; error?: Error }>;
}

describe('createTurns', () => {
  it('lets one file run at a time, in order, and goes on after one that failed', async () => {
    const turns = createTurns();
    const log: string[] = [];
    const file = async (name: string, fails = false) => {
      const leave = await turns.take();
      try {
        log.push(`${name} starts`);
        await new Promise((r) => setTimeout(r, 100));
        log.push(`${name} ends`);
        if (fails) throw new Error(name);
      } finally {
        leave();
      }
    };
    const all = Promise.allSettled([file('a'), file('b', true), file('c')]);
    await vi.runAllTimersAsync();
    await all;
    expect(log).toEqual(['a starts', 'a ends', 'b starts', 'b ends', 'c starts', 'c ends']);
  });
});

describe('sendPiece', () => {
  const send = () => outcome(sendPiece('/part', new Blob(['x']), noop));

  it('does not give up a slow piece that keeps moving', async () => {
    script = ['slow'];
    expect(await send()).toEqual({ value: 'answer 200' });
    expect(sent).toBe(1);
  });

  it('sends a piece again after a drop, a stall and a server error', async () => {
    script = ['drop', 'stall', 502, 200];
    expect(await send()).toEqual({ value: 'answer 200' });
    expect(sent).toBe(4);
  });

  it('stops after the last try with words for the person', async () => {
    script = Array(50).fill('drop');
    expect((await send()).error?.message).toContain('Add the same files again to carry on');
    expect(sent).toBe(RETRY_WAITS_MS.length + 1);
  });

  it('does not try again when the server refuses the person', async () => {
    script = [401];
    expect((await send()).error).toBeInstanceOf(UploadRefused);
    expect(sent).toBe(1);
  });
});

describe('waitForOutcome', () => {
  const answers = (...states: (object | null)[]) => {
    const left = [...states];
    return async () => {
      const next = left.shift();
      if (!next) throw new TypeError('Failed to fetch');
      return new Response(JSON.stringify(next));
    };
  };

  it('asks until the layer is there, through a missed answer', async () => {
    const ask = answers({ state: 'working' }, null, { state: 'done', layer: 'L1' });
    expect(await outcome(waitForOutcome<string>(ask))).toEqual({ value: 'L1' });
  });

  it('passes on why it failed', async () => {
    const ask = answers({ state: 'failed', detail: 'None of the 2 photos has a GPS position' });
    expect((await outcome(waitForOutcome<string>(ask))).error?.message).toBe('None of the 2 photos has a GPS position');
  });
});
