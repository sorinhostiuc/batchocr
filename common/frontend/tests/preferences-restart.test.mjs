import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildNextPrefs,
  chooseStartupPrefs,
  prefsRevision,
} from '../src/prefs-store.mjs';


test('deselectarea anonimizării supraviețuiește unui restart înainte de mirror', () => {
  const durableBefore = {
    anonymize: { enabled: true, cnp: true },
    _prefsRevision: 7,
  };
  const firstSession = chooseStartupPrefs(durableBefore, durableBefore);
  const localAfterClick = buildNextPrefs(
    firstSession,
    { anonymize: { enabled: false, cnp: true } },
    '2026-07-14T10:00:00.000Z',
  );

  // Simulează închiderea imediată: backendul are încă revizia veche, dar
  // localStorage a primit sincron click-ul utilizatorului.
  const secondSession = chooseStartupPrefs(durableBefore, localAfterClick);

  assert.equal(secondSession.anonymize.enabled, false);
  assert.ok(prefsRevision(secondSession) > prefsRevision(durableBefore));
});


test('prefs.json legacy dezactivat câștigă în fața unui localStorage stale', () => {
  const durableLegacy = { anonymize: { enabled: false } };
  const staleLocal = { anonymize: { enabled: true } };

  const restarted = chooseStartupPrefs(durableLegacy, staleLocal);

  assert.equal(restarted.anonymize.enabled, false);
});


test('deselectarea legacy locală nu este reactivată de copia durabilă veche', () => {
  const durableLegacy = { anonymize: { enabled: true, cnp: true } };
  const localLegacy = { anonymize: { enabled: false, cnp: true } };

  const restarted = chooseStartupPrefs(durableLegacy, localLegacy);

  assert.equal(restarted.anonymize.enabled, false);
});


test('după mirror, două restarturi consecutive păstrează anonimizarea oprită', () => {
  const initial = { anonymize: { enabled: true }, _prefsRevision: 2 };
  const disabled = buildNextPrefs(initial, { anonymize: { enabled: false } }, '2026-07-14T10:01:00.000Z');

  const restartOne = chooseStartupPrefs(disabled, disabled);
  const restartTwo = chooseStartupPrefs(restartOne, restartOne);

  assert.equal(restartOne.anonymize.enabled, false);
  assert.equal(restartTwo.anonymize.enabled, false);
  assert.equal(prefsRevision(restartTwo), prefsRevision(disabled));
});


test('credentialele nu sunt propagate în preferințele restartate', () => {
  const initial = { anonymize: { enabled: false }, _prefsRevision: 1 };
  const saved = buildNextPrefs(initial, {
    vlm: { common: { apiKey: 'secret', serverUrl: 'https://example.invalid/v1' } },
  });

  const restarted = chooseStartupPrefs(saved, saved);

  assert.equal(restarted.vlm.common.apiKey, undefined);
  assert.equal(restarted.vlm.common.serverUrl, 'https://example.invalid/v1');
});
