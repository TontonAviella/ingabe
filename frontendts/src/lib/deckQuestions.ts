import type { DroneCard, DroneDeck } from '@/hooks/useDroneCards';

const ANSWERED: DroneCard['status'][] = ['ready', 'partly', 'working'];

/** A deck's questions in the order the server keeps for them: those this photo answers, and those it cannot, under the
 * reason why. What Ingabe does not answer anywhere yet is in neither: that is ours to do, not the reader's to read. Nor is
 * what a person has to ask for first, for a reader who may only look (`mayEdit`) and could not. */
export function deckQuestions(
  deck: Pick<DroneDeck, 'services' | 'order' | 'later'>,
  mayEdit: boolean,
): {
  answered: DroneCard[];
  later: { why: string; cards: DroneCard[] }[];
} {
  const cards = deck.services.flatMap((service) => service.cards);
  const place = (card: DroneCard) => deck.order?.indexOf(card.id) ?? 0;
  const later = (deck.later ?? []).map(({ why, cards: ids }) => ({ why, cards: cards.filter((card) => ids.includes(card.id)) }));
  const held = new Set(later.flatMap((group) => group.cards.map((card) => card.id)));
  return {
    answered: cards
      .filter((card) => ANSWERED.includes(card.status) && !held.has(card.id) && (mayEdit || !card.must_ask))
      .sort((a, b) => place(a) - place(b)),
    later: later.filter((group) => group.cards.length > 0),
  };
}

// Words that say nothing of what is asked about.
const COMMON = new Set(
  'the and are can did does for from has have how many much our that this was were what when where which who why will with your'.split(' '),
);

/** The answered questions to offer beside the question box: while nothing is typed the day's own set, new each day (Roger,
 * 2026-10-25; the list in the drawer keeps its order), then those the typed words are about, the closest first. */
export function suggested(answered: DroneCard[], typed: string, today: string[] = [], most = 3): DroneCard[] {
  const words = (typed.toLowerCase().match(/\p{L}{3,}/gu) ?? []).filter((word) => !COMMON.has(word));
  if (!typed.trim()) {
    const first = answered.filter((card) => today.includes(card.id));
    return [...first, ...answered.filter((card) => !today.includes(card.id))].slice(0, most);
  }
  const hits = (card: DroneCard) => {
    const said = `${card.question} ${card.preview}`.toLowerCase();
    return words.filter((word) => said.includes(word)).length;
  };
  return answered
    .map((card) => ({ card, hits: hits(card) }))
    .filter((one) => one.hits > 0)
    .sort((a, b) => b.hits - a.hits)
    .slice(0, most)
    .map((one) => one.card);
}
