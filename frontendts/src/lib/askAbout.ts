// What a question typed on the map or under Ask Sage is about. The box says it in words: until 2026-12-22 a tapped photo went
// along with every question, and only an icon without a name told so.

export interface Asked {
  /** What was tapped on the map and still has its card open; it is sent with the question by itself. */
  tapped: 'photo' | 'thing' | null;
  /** The plot, field or registered parcel that is picked: its name, and how Sage is told which one it is. `tapped`: its card is
   * open on the map beside the chat, as a tapped thing's is. */
  land: { name: string; about: string; tapped?: boolean } | null;
  /** A farm's map has plots. */
  farm: boolean;
  /** The box stands under an open chat, which has its subject already. */
  inChat?: boolean;
}

/** The land a question is about: under an open chat only the one whose card stands on the map. */
const landMeant = ({ tapped, land, inChat }: Asked) => (land && !tapped && (land.tapped || !inChat) ? land : null);

/** What stands in the empty box. */
export function boxSays(asked: Asked): string {
  const { tapped, farm, inChat } = asked;
  if (tapped) return tapped === 'photo' ? 'Ask about the photo you tapped…' : 'Ask about what you tapped…';
  const land = landMeant(asked);
  if (land) return `Ask about ${land.name}…`;
  if (inChat) return 'Continue this chat…';
  return farm ? 'Ask about this photo, a plot or a place…' : 'Ask about this photo, the map or a place…';
}

const NAMES_A_PARCEL = /\b\d(\s*\/\s*\d+){4}\b/;

/** The question as it is sent. */
export function asSent(question: string, asked: Asked): string {
  const land = NAMES_A_PARCEL.test(question) ? null : landMeant(asked); // it says itself which land it is about
  return land ? `${land.about} ${question}` : question;
}
