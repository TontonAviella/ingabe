import { act } from 'react';
import { beforeEach, expect, it } from 'vitest';
import { useHiddenLayers } from '@/hooks/useHiddenLayers';
import type { MapLayer } from '@/lib/types';
import { mount } from '@/test/dom';

const plan = (id: string) => ({ id, name: id, type: 'vector', metadata: {} }) as unknown as MapLayer;
const LAYERS = [plan('A'), plan('B')];

function Window({ name, press }: { name: string; press: Record<string, (layer: string) => void> }) {
  const { hidden, toggle } = useHiddenLayers(LAYERS, false);
  press[name] = toggle;
  return <p>{`${name} hides ${hidden.join(' ') || 'nothing'}`}</p>;
}

beforeEach(() => localStorage.clear());

it('two windows on one map do not undo what the other put away', async () => {
  const press: Record<string, (layer: string) => void> = {};
  await act(async () => {
    mount(<Window name="first" press={press} />);
    mount(<Window name="second" press={press} />);
  });
  await act(async () => press.first('A'));
  await act(async () => press.second('B')); // it opened before A was put away, and wrote its own whole list
  expect(JSON.parse(localStorage.getItem('ingabe.layersShown') ?? '{}')).toEqual({ A: false, B: false });
  await act(async () => press.first('A'));
  expect(JSON.parse(localStorage.getItem('ingabe.layersShown') ?? '{}')).toEqual({ A: true, B: false });
});
