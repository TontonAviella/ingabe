import { describe, expect, it } from 'vitest';
import type { DroneCard } from '@/hooks/useDroneCards';
import { deckQuestions, suggested } from '@/lib/deckQuestions';

const card = (id: string, status: DroneCard['status'], question = id, preview = ''): DroneCard => ({
  id,
  status,
  question,
  preview,
  service: 1,
  service_name: 'Plants',
  status_label: '',
});

describe("a photo's questions", () => {
  const services = [
    { service: 1, name: 'Plants', cards: [card('count', 'working'), card('gaps', 'cant_tell'), card('weeds', 'to_build')] },
    { service: 2, name: 'Land', cards: [card('plots', 'ready'), card('grown', 'needs_flight')] },
  ];

  it('are the answered ones in the order the server keeps, and the others under the reason, each reason once', () => {
    const { answered, later } = deckQuestions(
      {
        services,
        order: ['plots', 'gaps', 'count', 'grown', 'weeds'],
        later: [
          { why: 'warm, low sun', cards: ['gaps'] },
          { why: 'only one photo', cards: ['grown'] },
          { why: 'nothing under it', cards: [] },
        ],
      },
      true,
    );
    expect(answered.map((c) => c.id)).toEqual(['plots', 'count']);
    expect(later.map(({ why, cards }) => [why, cards.map((c) => c.id)])).toEqual([
      ['warm, low sun', ['gaps']],
      ['only one photo', ['grown']],
    ]);
  });

  it('never stand in both lists, and what Ingabe does not answer anywhere yet stands in neither', () => {
    const { answered, later } = deckQuestions({ services, later: [{ why: 'warm, low sun', cards: ['plots'] }] }, true);
    expect(answered.map((c) => c.id)).toEqual(['count']);
    expect(JSON.stringify([answered, later])).not.toContain('weeds');
  });
});

describe('the questions offered over the question box', () => {
  const plots = card('plots', 'ready', 'Where are the plots, and how big is each?', '17 plots');
  const count = card('count', 'ready', 'How many plants does each plot hold?', 'Most hold 7 to 9 plants a square metre');
  const water = card('water', 'ready', 'How much water are the crop and the soil using?');
  const soil = card('soil', 'ready', 'What is this soil likely short of?');
  const all = [plots, count, water, soil];

  it("are the day's own set while nothing is typed, filled up from the rest", () => {
    expect(suggested(all, '', ['soil', 'water']).map((c) => c.id)).toEqual(['water', 'soil', 'plots']);
    expect(suggested(all, '  ', []).map((c) => c.id)).toEqual(['plots', 'count', 'water']);
  });

  it('are the ones the typed words are about, the closest first', () => {
    expect(suggested(all, 'plants in each plot').map((c) => c.id)).toEqual(['count', 'plots']);
    expect(suggested(all, 'Soil water').map((c) => c.id)).toEqual(['water', 'soil']);
  });

  it('are none when the words fit nothing, or say nothing', () => {
    expect(suggested(all, 'price of maize')).toEqual([]);
    expect(suggested(all, 'how much is the')).toEqual([]);
  });
});
