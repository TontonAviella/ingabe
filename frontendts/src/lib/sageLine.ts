import type { AnswerPiece, MapTreeResponse, SanitizedMessage } from '@/lib/types';

// What the open chat's line brings while Sage works: her steps, her answer piece by piece, and each message as it is saved. A line can break, and a
// person can open another chat meanwhile. So steps and pieces count only as long as the line they came on, and what is saved is the truth: until
// 2 Jan 2027 "Sage is working…" stayed for good when a step ended unheard, also in the other chat, where the button to send had become one to stop.
// Every order of questions, breaks and answers was tried on a model of this (TLA+).

/** The answer as far as it was heard. */
export interface Writing {
  chat: number;
  turn: string | null;
  pieces: number;
  text: string;
}

/** The answer with one more piece. After a break some may be missing: an answer with a hole in it is not shown, it comes whole when it is saved. */
export function withPiece(sofar: Writing | null, next: AnswerPiece): Writing | null {
  const before = next.piece === 0 ? { chat: next.conversation_id, turn: next.turn_id, pieces: 0, text: '' } : sofar;
  if (before?.chat !== next.conversation_id || before.turn !== next.turn_id || before.pieces !== next.piece) return null;
  return { ...before, pieces: next.piece + 1, text: before.text + next.token };
}

/** The conversation with a message the server just saved: it stands there at once, before the conversation is asked for again. */
export function withMessage(tree: MapTreeResponse | undefined, said: SanitizedMessage): MapTreeResponse | undefined {
  const node = tree?.tree.find((n) => n.map_id === said.map_id);
  if (!tree || !node || node.messages.some((m) => m.id === said.id)) return tree;
  return { ...tree, tree: tree.tree.map((n) => (n === node ? { ...n, messages: [...n.messages, said] } : n)) };
}

/** The last message of the conversation, whichever version of the map it was written on. */
export function lastMessage(tree: MapTreeResponse | null | undefined): SanitizedMessage | undefined {
  const said = (tree?.tree ?? []).flatMap((node) => node.messages).filter((m) => m.role !== 'system');
  const when = (m: SanitizedMessage) => new Date(m.created_at ?? 0).getTime();
  return said.reduce<SanitizedMessage | undefined>((last, m) => (last && when(last) > when(m) ? last : m), undefined);
}

/** Whether the conversation still waits for Sage: it ends with a question, with what a step brought, or with words on the way to a step
 * (_waits_for_sage in src/routes/message_routes.py is the same rule). */
export function waitsForSage(tree: MapTreeResponse | null | undefined): boolean {
  const last = lastMessage(tree);
  return !!last && (last.role !== 'assistant' || !last.content?.trim() || last.has_tool_calls);
}
