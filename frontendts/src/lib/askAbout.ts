// What a question typed on the map or under Ask Sage is about. The box says it in words: until 2026-12-22 a tapped photo went
// along with every question, and only an icon without a name told so.

export interface Asked {
  /** What was tapped on the map and still has its card open; it is sent with the question by itself. */
  tapped: 'photo' | 'thing' | null;
  /** The plot or field that is picked: its name, and how Sage is told which one it is. */
  land: { name: string; about: string } | null;
  /** A farm's map has plots. */
  farm: boolean;
  /** The box stands under an open chat, which has its subject already. */
  inChat?: boolean;
}

/** What stands in the empty box. */
export function boxSays({ tapped, land, farm, inChat }: Asked): string {
  if (tapped) return tapped === 'photo' ? 'Ask about the photo you tapped…' : 'Ask about what you tapped…';
  if (inChat) return 'Continue this chat…';
  if (land) return `Ask about ${land.name}…`;
  return farm ? 'Ask about this photo, a plot or a place…' : 'Ask about this photo, the map or a place…';
}

/** The question as it is sent. */
export function asSent(question: string, { tapped, land, inChat }: Asked): string {
  return land && !tapped && !inChat ? `${land.about} ${question}` : question;
}
