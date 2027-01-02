// What a question typed on the map or under Ask Sage is about. The box says it in words: until 2026-12-22 a tapped photo went
// along with every question, and only an icon without a name told so.

export interface Asked {
  /** What was tapped on the map and still has its card open; it is sent with the question by itself. */
  tapped: 'photo' | 'thing' | null;
  /** The plot, field, registered parcel or place that is picked: its name, and how Sage is told which one it is. `tapped`: its card is
   * open on the map beside the chat, as a tapped thing's is, or it stands over the box with its maps (LandInChat). `place`: a village,
   * a cell, a sector or a district. */
  land: { name: string; about: string; tapped?: boolean; place?: boolean } | null;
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
  return farm ? 'Ask about this photo, parcel or place…' : 'Ask about this photo, the map or a place…';
}

const NAMES_A_PARCEL = /\b\d(\s*\/\s*\d+){4}\b/;
const NAMES_THE_FARM = /\b(?:farms?|fields?|plots?|parcels?|drone|photos?)\b/i;

/** A question that says itself which land it is about: another parcel, or with a village on the map something on the farm. One that
 * names another place goes out as it is asked: Sage reads it as about that place (sage_routing._OPEN_LAND). */
const namesItsLand = (question: string, { land }: Asked) =>
  NAMES_A_PARCEL.test(question) || (!!land?.place && NAMES_THE_FARM.test(question));

/** The question as it is sent. */
export function asSent(question: string, asked: Asked): string {
  const land = namesItsLand(question, asked) ? null : landMeant(asked);
  return land ? `${land.about} ${question}` : question;
}
