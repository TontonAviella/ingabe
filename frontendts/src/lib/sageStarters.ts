import type { AskSage } from '@/lib/cardAnswer';

// Questions offered on Sage's start screen, so a first-time reader sees what can be asked and can ask it with one
// tap. Each one is a case of the routing test, word for word (evals/sage_routing/cases/starters.jsonl; held by
// src/dependencies/test_sage_starters.py): a question is offered here only while Sage is measured to take it to
// the right tool.
//
// On a photo the server's own list for it comes first (the deck's ask_sage: written from what the photo shows). These
// three are for a photo whose questions cannot be read: until 2026-12-21 they stood on every photo, and on one taken in
// warm, low sun two of them asked for what the photo cannot tell.

export const FARM_PHOTO_STARTERS = [
  'How healthy are the crops on this photo?',
  'Which plots on this photo have gaps or yellow leaves?',
  'Has it rained enough around this farm this season?',
];

export const FARM_STARTERS = [
  'Has it rained enough here this season?',
  'What is the rain forecast for the next 10 days here?',
  'Is it drier than normal here right now?',
];

export const TOWER_STARTERS = [
  'Which tower photos still need checking?',
  'What equipment is on this tower?',
  'Is strong wind or a storm expected here in the next days?',
];

/** The questions to start from, each as it is read and as it is asked: by the project's industry and, on a farm, whether
 * a photo is on the map. `ofPhoto`: the server's questions for that photo; null while there are none. */
export function sageStarters(farmProject: boolean, photoOnMap: boolean, ofPhoto: AskSage[] | null = null): AskSage[] {
  if (photoOnMap && ofPhoto) return ofPhoto;
  const standing = !farmProject ? TOWER_STARTERS : photoOnMap ? FARM_PHOTO_STARTERS : FARM_STARTERS;
  return standing.map((question) => ({ label: question, prompt: question }));
}
