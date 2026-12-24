import { toast } from 'sonner';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CHAT_CONNECTION_TOAST, chatFailed, chatShouldConnect } from '@/lib/chatConnection';

vi.mock('sonner', () => ({ toast: { error: vi.fn(), dismiss: vi.fn() } }));

const base = { conversationId: 7, isReady: true, isSignedOut: false, isTabVisible: true, hiddenTimeoutExpired: false };

describe('the Sage chat connection', () => {
  it('connects in a conversation when signed in', () => {
    expect(chatShouldConnect(base)).toBe(true);
  });

  it('never connects while signed out, so no pop-ups on the sign-in screen (2026-10-24)', () => {
    expect(chatShouldConnect({ ...base, isSignedOut: true })).toBe(false);
  });

  it('waits until the sign-in is known', () => {
    expect(chatShouldConnect({ ...base, isReady: false })).toBe(false);
  });

  it('stays closed outside a conversation and after a long hidden tab', () => {
    expect(chatShouldConnect({ ...base, conversationId: null })).toBe(false);
    expect(chatShouldConnect({ ...base, isTabVisible: false, hiddenTimeoutExpired: true })).toBe(false);
    expect(chatShouldConnect({ ...base, isTabVisible: false, hiddenTimeoutExpired: false })).toBe(true);
  });
});

describe('a chat whose connection fails', () => {
  const forget = vi.fn();
  const fail = (known: number[] | undefined, now: number[] | Error) =>
    chatFailed({
      id: 7,
      known: known?.map((id) => ({ id })),
      askWhichThereAre: async () => {
        if (now instanceof Error) throw now;
        return now.map((id) => ({ id }));
      },
      forget,
    });
  afterEach(() => vi.clearAllMocks());

  it('is forgotten without a word when it was deleted before the page opened (24 Dec 2026)', async () => {
    await fail([8, 9], [8, 9]);
    await fail(undefined, []); // also before the page has its list of chats
    expect(forget.mock.calls).toEqual([[7], [7]]);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('is forgotten, and the notice goes, when it is deleted on another device while it is open', async () => {
    await fail([7, 8], [8]);
    expect(forget).toHaveBeenCalledExactlyOnceWith(7);
    expect(toast.dismiss).toHaveBeenCalledWith(CHAT_CONNECTION_TOAST);
  });

  it('stays, and the page says it is reconnecting, when the server still has it', async () => {
    await fail([7, 8], [7, 8]);
    expect(toast.error).toHaveBeenCalledOnce();
    expect(forget).not.toHaveBeenCalled();
    expect(toast.dismiss).not.toHaveBeenCalled();
  });

  it('stays while the server is away, as in a restart', async () => {
    await fail([7], new Error('502'));
    await fail(undefined, new Error('502'));
    expect(forget).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledOnce();
  });
});
