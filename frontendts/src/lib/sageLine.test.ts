import { describe, expect, it } from 'vitest';
import { lastMessage, type Writing, waitsForSage, withMessage, withPiece } from '@/lib/sageLine';
import type { AnswerPiece, MapTreeResponse, SanitizedMessage } from '@/lib/types';

const piece = (n: number, token: string, turn = 'T1', chat = 7): AnswerPiece => ({
  conversation_id: chat,
  turn_id: turn,
  token,
  piece: n,
  done: false,
});
const hear = (...pieces: AnswerPiece[]) => pieces.reduce<Writing | null>(withPiece, null);

describe('an answer, piece by piece', () => {
  it('grows while every piece is heard, and a new one starts anew', () => {
    expect(hear(piece(0, 'The plants '), piece(1, 'are green.'))?.text).toBe('The plants are green.');
    expect(hear(piece(0, 'The plants'), piece(0, 'It rained', 'T2'))?.text).toBe('It rained');
    // words on the way to a step, then the answer: one turn, counted anew after each
    expect(hear(piece(0, 'Let me check…'), piece(0, 'The plants'), piece(1, ' are green.'))?.text).toBe('The plants are green.');
  });

  it('with a piece missing is not shown, whatever comes after', () => {
    expect(hear(piece(0, 'The plants '), piece(2, 'green.'))).toBeNull();
    expect(hear(piece(0, 'The plants '), piece(2, 'not '), piece(3, 'green.'))).toBeNull();
    expect(hear(piece(1, 'are green.'))).toBeNull();
    expect(hear(piece(0, 'The plants '), piece(1, 'are green.', 'T2'))).toBeNull();
    expect(hear(piece(0, 'The plants '), piece(1, 'are green.', 'T1', 8))).toBeNull();
  });
});

const said = (id: number, role: string, content: string, at = id, more: Partial<SanitizedMessage> = {}): SanitizedMessage => ({
  id,
  role,
  content,
  has_tool_calls: false,
  map_id: 'M1',
  created_at: `2027-01-02T08:00:${String(at).padStart(2, '0')}Z`,
  ...more,
});
const tree = (...nodes: SanitizedMessage[][]): MapTreeResponse => ({
  project_id: 'P1',
  tree: nodes.map((messages, i) => ({
    map_id: `M${i + 1}`,
    messages,
    fork_reason: null,
    created_on: '2027-01-02T08:00:00Z',
    diff_from_previous: null,
  })),
});

describe('a message that was just saved', () => {
  it('stands in the conversation once, on the version of the map it was written on', () => {
    const asked = tree([said(1, 'user', 'How green is it?')], []);
    const answered = withMessage(asked, said(2, 'assistant', 'Green.'));
    expect(answered?.tree.map((n) => n.messages.length)).toEqual([2, 0]);
    expect(withMessage(answered, said(2, 'assistant', 'Green.'))).toBe(answered);
    expect(asked.tree[0].messages).toHaveLength(1); // the old one is left as it was
  });

  it('on a version that is not known yet waits for the conversation to be asked for', () => {
    const asked = tree([said(1, 'user', 'How green is it?')]);
    expect(withMessage(asked, said(2, 'assistant', 'Green.', 2, { map_id: 'M9' }))).toBe(asked);
    expect(withMessage(undefined, said(2, 'assistant', 'Green.'))).toBeUndefined();
  });
});

describe('a conversation waits for Sage', () => {
  it.each([
    ['a question', said(3, 'user', 'And last year?'), true],
    ['what a step brought', said(3, 'tool', ''), true],
    ['words on the way to a step', said(3, 'assistant', 'Let me check…', 3, { has_tool_calls: true }), true],
    ['an empty line', said(3, 'assistant', '  '), true],
    ['an answer', said(3, 'assistant', 'Greener.'), false],
  ])('when it ends with %s: %#', (_what, last, waits) => {
    expect(waitsForSage(tree([said(1, 'user', 'How green is it?'), said(2, 'assistant', 'Green.'), last]))).toBe(waits);
  });

  it('whichever version of the map the last message is on, and not before anything was asked', () => {
    // Sage added a layer: the question is on the version before it
    expect(waitsForSage(tree([said(1, 'user', 'Show me the leaf water.')], []))).toBe(true);
    expect(lastMessage(tree([said(1, 'user', 'Show me the leaf water.')], [said(2, 'assistant', 'Here.', 2, { map_id: 'M2' })]))?.id).toBe(
      2,
    );
    expect(waitsForSage(tree([], []))).toBe(false);
    expect(waitsForSage(null)).toBe(false);
  });
});
