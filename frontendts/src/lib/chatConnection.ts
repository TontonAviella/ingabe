// Whether the project page opens the Sage chat connection, the one notice it shows while reconnecting, and what happens to
// a chat that is gone.

import { toast } from 'sonner';

/** The id of the single "reconnecting" notice: errors update it in place instead of stacking new ones. */
export const CHAT_CONNECTION_TOAST = 'chat-connection';

/** Open the chat connection only in a conversation, with the sign-in known and present (never while signed out:
 * every refused handshake raised a pop-up, six in 30 s on the "Sign in to continue" screen, 2026-10-24), and while
 * the tab is visible or was hidden less than the grace period. */
export function chatShouldConnect(state: {
  conversationId: number | null;
  isReady: boolean;
  isSignedOut: boolean;
  isTabVisible: boolean;
  hiddenTimeoutExpired: boolean;
}): boolean {
  return state.conversationId !== null && state.isReady && !state.isSignedOut && (state.isTabVisible || !state.hiddenTimeoutExpired);
}

/** The connection to a chat failed. A chat the server still has: say so, the page keeps trying. One it has no more (deleted
 * here or on another device) is forgotten, without a word: the browser remembers the open chat, and until 24 Dec 2026 it
 * asked for a deleted one for ever and called that a lost connection (107 times in a week, all for one chat). */
export async function chatFailed(chat: {
  id: number;
  known: { id: number }[] | undefined;
  askWhichThereAre: () => Promise<{ id: number }[]>;
  forget: (id: number) => void;
}): Promise<void> {
  const has = (chats: { id: number }[] | undefined) => !!chats?.some((c) => c.id === chat.id);
  if (has(chat.known)) toast.error('Chat connection lost. Reconnecting…', { id: CHAT_CONNECTION_TOAST });
  const now = await chat.askWhichThereAre().catch(() => null); // no answer: the server is away, and the next try asks again
  if (now === null || has(now)) return;
  chat.forget(chat.id);
  toast.dismiss(CHAT_CONNECTION_TOAST);
}
