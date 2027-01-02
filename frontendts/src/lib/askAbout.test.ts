import { describe, expect, it } from 'vitest';
import { type Asked, asSent, boxSays } from '@/lib/askAbout';

const field = { name: 'Field 1', about: 'About Field 1, a field outlined by hand:' };
const map: Asked = { tapped: null, land: null, farm: true };
const question = 'is it weedy?';

describe('what a question is about', () => {
  it('is the whole map, until something on it is picked', () => {
    expect(boxSays(map)).toBe('Ask about this photo, parcel or place…');
    expect(boxSays({ ...map, farm: false })).toBe('Ask about this photo, the map or a place…');
    expect(asSent(question, map)).toBe(question);
  });

  it('is the land that is picked: the box says so, and Sage is told', () => {
    expect(boxSays({ ...map, land: field })).toBe('Ask about Field 1…');
    expect(asSent(question, { ...map, land: field })).toBe('About Field 1, a field outlined by hand: is it weedy?');
  });

  it('is what was tapped since, and then not the land as well', () => {
    const tapped: Asked = { ...map, tapped: 'photo', land: field };
    expect(boxSays(tapped)).toBe('Ask about the photo you tapped…');
    expect(boxSays({ ...tapped, tapped: 'thing' })).toBe('Ask about what you tapped…');
    expect(asSent(question, tapped)).toBe(question); // what was tapped goes along by itself
  });

  it('goes on in an open chat, unless something is tapped', () => {
    const chat: Asked = { ...map, land: field, inChat: true };
    expect(boxSays(chat)).toBe('Continue this chat…');
    expect(asSent(question, chat)).toBe(question); // the chat has its subject
    expect(boxSays({ ...chat, tapped: 'photo' })).toBe('Ask about the photo you tapped…');
  });

  it('is the parcel whose card stands on the map, under an open chat too', () => {
    const parcel = { name: 'Parcel 12', about: 'Parcel 9/01/01/01/12:', tapped: true };
    const chat: Asked = { ...map, land: parcel, inChat: true };
    expect(boxSays(chat)).toBe('Ask about Parcel 12…');
    expect(asSent('how green is it?', chat)).toBe('Parcel 9/01/01/01/12: how green is it?');
    expect(asSent('how green is 9/01/01/01/13?', chat)).toBe('how green is 9/01/01/01/13?'); // another one
  });

  it('is the place whose map shows, but not for a question about something on the farm under it', () => {
    const cell = { name: 'Kivumu cell', about: 'Kivumu cell, Ruganda sector, Karongi district:', tapped: true, place: true };
    const shown: Asked = { ...map, land: cell, inChat: true };
    expect(boxSays(shown)).toBe('Ask about Kivumu cell…');
    expect(asSent('how green is it?', shown)).toBe('Kivumu cell, Ruganda sector, Karongi district: how green is it?');
    for (const onTheFarm of ['which plots are thin?', 'how many plants on this photo?', 'how green is 9/01/01/01/13?'])
      expect(asSent(onTheFarm, shown)).toBe(onTheFarm);
    const parcel: Asked = { ...map, land: { name: 'Parcel 12', about: 'Parcel 9/01/01/01/12:', tapped: true } };
    expect(asSent('which crop is on this field?', parcel)).toBe('Parcel 9/01/01/01/12: which crop is on this field?'); // the parcel is that field
  });
});
