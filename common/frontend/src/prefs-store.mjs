export const PREFS_REVISION_KEY = '_prefsRevision';

export function clonePrefs(value) {
  try {
    return JSON.parse(JSON.stringify(value || {}));
  } catch {
    return { ...(value || {}) };
  }
}

export function stripSensitiveSettings(value) {
  const sensitive = new Set([
    'apikey', 'accesstoken', 'authtoken', 'authorization',
    'bearertoken', 'clientsecret', 'password',
  ]);
  if (Array.isArray(value)) return value.map(stripSensitiveSettings);
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(
    Object.entries(value)
      .filter(([key]) => !sensitive.has(String(key).toLowerCase().replace(/[^a-z0-9]/g, '')))
      .map(([key, item]) => [key, stripSensitiveSettings(item)]),
  );
}

export function normalizePrefs(value) {
  const prefs = value && typeof value === 'object' && !Array.isArray(value)
    ? clonePrefs(stripSensitiveSettings(value))
    : {};
  if (!prefs._ow_default_v2) {
    if (typeof prefs.overwrite !== 'boolean') prefs.overwrite = true;
    prefs._ow_default_v2 = true;
  }
  return prefs;
}

export function prefsRevision(prefs) {
  const revision = Number(prefs?.[PREFS_REVISION_KEY]);
  return Number.isSafeInteger(revision) && revision >= 0 ? revision : 0;
}

export function chooseStartupPrefs(durablePrefs, localPrefs) {
  const durable = normalizePrefs(durablePrefs);
  const local = normalizePrefs(localPrefs);
  const durableHasData = Object.keys(durablePrefs || {}).length > 0;
  const localHasData = Object.keys(localPrefs || {}).length > 0;
  const durableRevision = prefsRevision(durable);
  const localRevision = prefsRevision(local);

  if (localRevision > durableRevision) return local;
  if (durableRevision > localRevision) return durable;
  // La aceeași revizie, copia durabilă este autoritară. Excepția este o
  // dezactivare explicită a anonimizării: versiunile vechi puteau lăsa cele
  // două copii divergente fără să aibă revizii, iar opțiunea reapărea bifată.
  const selected = durableHasData ? durable : (localHasData ? local : durable);
  const durableAnonOff = durablePrefs?.anonymize?.enabled === false;
  const localAnonOff = localPrefs?.anonymize?.enabled === false;
  if (durableAnonOff || localAnonOff) {
    selected.anonymize = {
      ...(selected.anonymize || {}),
      enabled: false,
    };
  }
  return selected;
}

export function buildNextPrefs(current, patch, updatedAt = new Date().toISOString()) {
  const safePatch = stripSensitiveSettings(patch || {});
  return normalizePrefs({
    ...normalizePrefs(current),
    ...safePatch,
    [PREFS_REVISION_KEY]: Math.max(prefsRevision(current), prefsRevision(safePatch)) + 1,
    _prefsUpdatedAt: updatedAt,
  });
}
