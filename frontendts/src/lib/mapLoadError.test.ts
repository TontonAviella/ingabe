import { describe, expect, it } from 'vitest';
import { isConnectionFailure, layerFailureMessage, noMapMessage, refusedWithoutWords, serverFailureMessage } from './mapLoadError';

describe('isConnectionFailure', () => {
  it('is true when the request got no answer', () => {
    // MapLibre's AJAXError for a tile on a dropped connection, as seen on the phone
    expect(isConnectionFailure(0, 'AJAXError: Failed to fetch (0): https://example.test/api/layer/L1/21/1/2.png')).toBe(true);
    expect(isConnectionFailure(undefined, 'Failed to fetch')).toBe(true);
    expect(isConnectionFailure(undefined, 'NetworkError when attempting to fetch resource.')).toBe(true);
    expect(isConnectionFailure(undefined, 'Load failed')).toBe(true);
  });

  it('is false when the server answered, whatever the words', () => {
    expect(isConnectionFailure(500, 'Failed to fetch')).toBe(false);
    expect(isConnectionFailure(401, 'Unauthorized')).toBe(false);
    expect(isConnectionFailure(undefined, 'Bad response code: 423')).toBe(false);
    expect(isConnectionFailure(undefined, undefined)).toBe(false);
  });
});

describe('serverFailureMessage', () => {
  it('is the same line for every tile with the same status', () => {
    expect(serverFailureMessage(500)).toBe(serverFailureMessage(500));
    expect(serverFailureMessage(500)).not.toContain('http');
    expect(serverFailureMessage(500)).not.toBe(serverFailureMessage(503));
  });
});

describe('a layer that cannot be drawn, and a map that cannot', () => {
  // until 2026-12-22 the screen said "PostGIS query errored while executing", and an empty black map said nothing
  it('say what the reader can do, in words a reader has', () => {
    for (const line of [422, 500, 502].map(layerFailureMessage)) {
      expect(line).toMatch(/Ask Sage|try again/);
      expect(line).not.toMatch(/PostGIS|query|database|render/i);
    }
    const said = '{"type":"webglcontextcreationerror","message":"Failed to initialize WebGL"}'; // MapLibre's own words
    expect(noMapMessage(said)).toMatch(/graphics acceleration/);
    expect(noMapMessage('Container not found')).toMatch(/Refresh the page/);
  });
});

describe('refusedWithoutWords', () => {
  it('never shows a gateway\'s own words or a bare "Request failed"', () => {
    for (const status of [400, 401, 403, 404, 500, 502, 503, 504]) {
      const line = refusedWithoutWords(status);
      expect(line).not.toMatch(/Request failed|Bad Gateway|HTTP|fetch/i);
      expect(line.endsWith('.')).toBe(true);
    }
    expect(refusedWithoutWords(502)).toBe('The server is not answering right now (502). Try again in a moment.');
    expect(refusedWithoutWords(401)).toBe('Your session ended. Refresh the page to sign in again.');
    expect(refusedWithoutWords(500)).toBe('That did not work (error 500). Try again.');
  });
});
