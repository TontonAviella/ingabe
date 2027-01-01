import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { sendWhenFree } from '@/lib/askInTurn';

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

const answer = (status: number) => new Response(null, { status });

it('waits while Sage answers and sends each question once she is free, in the order they were asked', async () => {
  let free = false;
  const taken: string[] = [];
  const ask = (question: string) => async () => {
    if (!free) return answer(409);
    taken.push(question);
    return answer(200);
  };
  const both = Promise.all([sendWhenFree(1, ask('second')), sendWhenFree(1, ask('third'))]);
  await vi.advanceTimersByTimeAsync(30_000);
  expect(taken).toEqual([]);
  free = true;
  await vi.advanceTimersByTimeAsync(3_000);
  expect((await both).map((one) => one.status)).toEqual([200, 200]);
  expect(taken).toEqual(['second', 'third']);
});

it('gives up after Sage’s longest answer, and a question that could not be sent does not hold the next', async () => {
  const late = sendWhenFree(1, async () => answer(409));
  const broken = sendWhenFree(1, async () => {
    throw new TypeError('Failed to fetch');
  });
  const refused = expect(broken).rejects.toThrow('Failed to fetch');
  const next = sendWhenFree(1, async () => answer(200));
  await vi.advanceTimersByTimeAsync(210_000);
  expect((await late).status).toBe(409);
  await refused;
  expect((await next).status).toBe(200);
});

it('does not hold up a question in another chat', async () => {
  const waiting = sendWhenFree(1, async () => answer(409));
  const other = sendWhenFree(2, async () => answer(200));
  await vi.advanceTimersByTimeAsync(0);
  expect((await other).status).toBe(200);
  await vi.advanceTimersByTimeAsync(210_000);
  expect((await waiting).status).toBe(409);
});
