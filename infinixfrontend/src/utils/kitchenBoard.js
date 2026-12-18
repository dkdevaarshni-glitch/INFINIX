const PLACED_CONFIRMED_KEYS = new Set([
  'placed',
  'confirmed',
  'placed_or_confirmed',
  'placed / confirmed',
  'placed/confirmed',
  'placed_confirmed',
]);

const WRAPPER_KEYS = new Set(['data', 'result', 'board', 'columns', 'groups']);
const FLAT_LIST_KEYS = new Set(['orders', 'items', 'results']);
const METADATA_KEYS = new Set(['stations', 'prep_load', 'prep_capacity']);

function dedupeOrders(list) {
  const seen = new Set();
  const result = [];
  for (const order of list) {
    if (!order || typeof order !== 'object') continue;
    const key = order.id ?? order.order_id;
    if (key !== undefined && key !== null) {
      if (seen.has(key)) continue;
      seen.add(key);
    }
    result.push(order);
  }
  return result;
}

function emptyBoard(receivedKeys = [], unrecognized = false, meta = {}) {
  return {
    placed_or_confirmed: [],
    preparing: [],
    ready: [],
    collected: [],
    all_orders: [],
    stations: meta.stations ?? null,
    prep_load: meta.prep_load ?? null,
    prep_capacity: meta.prep_capacity ?? null,
    unrecognized,
    received_keys: receivedKeys,
  };
}

function extractMetadata(obj, fallback = {}) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
    return {
      stations: fallback.stations ?? null,
      prep_load: fallback.prep_load ?? null,
      prep_capacity: fallback.prep_capacity ?? null,
    };
  }
  return {
    stations: Array.isArray(obj.stations) ? obj.stations : fallback.stations ?? null,
    prep_load: obj.prep_load !== undefined ? obj.prep_load : fallback.prep_load ?? null,
    prep_capacity:
      obj.prep_capacity !== undefined ? obj.prep_capacity : fallback.prep_capacity ?? null,
  };
}

function groupFlatOrders(orders, receivedKeys = [], meta = {}) {
  const placedOrConfirmed = [];
  const preparing = [];
  const ready = [];
  const collected = [];
  let matchedAnyStatus = false;

  for (const order of orders) {
    if (!order || typeof order !== 'object') continue;
    const status = String(order.status || '').toUpperCase();
    if (status === 'PLACED' || status === 'CONFIRMED') {
      placedOrConfirmed.push(order);
      matchedAnyStatus = true;
    } else if (status === 'PREPARING') {
      preparing.push(order);
      matchedAnyStatus = true;
    } else if (status === 'READY') {
      ready.push(order);
      matchedAnyStatus = true;
    } else if (status === 'COLLECTED') {
      collected.push(order);
      matchedAnyStatus = true;
    }
  }

  const dedupedPlaced = dedupeOrders(placedOrConfirmed);
  const dedupedPreparing = dedupeOrders(preparing);
  const dedupedReady = dedupeOrders(ready);
  const dedupedCollected = dedupeOrders(collected);

  return {
    placed_or_confirmed: dedupedPlaced,
    preparing: dedupedPreparing,
    ready: dedupedReady,
    collected: dedupedCollected,
    all_orders: dedupeOrders([
      ...dedupedPlaced,
      ...dedupedPreparing,
      ...dedupedReady,
      ...dedupedCollected,
    ]),
    stations: meta.stations ?? null,
    prep_load: meta.prep_load ?? null,
    prep_capacity: meta.prep_capacity ?? null,
    unrecognized: orders.length > 0 && !matchedAnyStatus,
    received_keys: receivedKeys,
  };
}

function findSingleWrapperValue(obj) {
  const entries = Object.entries(obj);
  const nonMetaEntries = entries.filter(([k]) => !METADATA_KEYS.has(k.toLowerCase()));
  if (nonMetaEntries.length !== 1) return null;
  const [wrapperKey, wrapperVal] = nonMetaEntries[0];
  if (WRAPPER_KEYS.has(wrapperKey.trim().toLowerCase()) && wrapperVal && typeof wrapperVal === 'object') {
    return wrapperVal;
  }
  return null;
}

/**
 * Normalizes kitchen board responses from GET /kitchen/board (or array order lists).
 * Supports:
 *  - One-level unwrapping when wrapped under data, result, board, columns, or groups
 *  - Flat arrays at root or under orders, items, or results
 *  - Grouped object keys in any case (placed, confirmed, placed_or_confirmed, preparing, ready, collected)
 *    with PLACED and CONFIRMED merged and deduplicated by id
 *  - Pass-through stations, prep_load, and prep_capacity metadata
 */
export function normalizeKitchenBoard(raw) {
  if (raw === null || raw === undefined) {
    return emptyBoard([], false);
  }

  if (Array.isArray(raw)) {
    return groupFlatOrders(raw, []);
  }

  if (typeof raw !== 'object') {
    return emptyBoard([], true);
  }

  const topLevelKeys = Object.keys(raw);
  if (topLevelKeys.length === 0) {
    return emptyBoard([], false);
  }

  const outerMeta = extractMetadata(raw);

  // Unwrap one level if wrapped under a single wrapper key (data, result, board, columns, groups)
  const unwrapped = findSingleWrapperValue(raw);
  const target = unwrapped || raw;
  const mergedMeta = extractMetadata(target, outerMeta);

  if (Array.isArray(target)) {
    return groupFlatOrders(target, topLevelKeys, mergedMeta);
  }

  // Check for flat order array under `orders`, `items`, or `results`
  for (const [key, value] of Object.entries(target)) {
    if (FLAT_LIST_KEYS.has(key.trim().toLowerCase()) && Array.isArray(value)) {
      return groupFlatOrders(value, topLevelKeys, mergedMeta);
    }
  }

  // Check grouped column arrays
  const placedOrConfirmedAcc = [];
  const preparingAcc = [];
  const readyAcc = [];
  const collectedAcc = [];
  let recognizedGroupCount = 0;

  for (const [key, value] of Object.entries(target)) {
    if (!Array.isArray(value)) continue;
    const normalizedKey = key.trim().toLowerCase();

    if (PLACED_CONFIRMED_KEYS.has(normalizedKey)) {
      placedOrConfirmedAcc.push(...value);
      recognizedGroupCount += 1;
    } else if (normalizedKey === 'preparing') {
      preparingAcc.push(...value);
      recognizedGroupCount += 1;
    } else if (normalizedKey === 'ready') {
      readyAcc.push(...value);
      recognizedGroupCount += 1;
    } else if (normalizedKey === 'collected') {
      collectedAcc.push(...value);
      recognizedGroupCount += 1;
    }
  }

  if (recognizedGroupCount === 0) {
    return emptyBoard(topLevelKeys, true, mergedMeta);
  }

  const dedupedPlaced = dedupeOrders(placedOrConfirmedAcc);
  const dedupedPreparing = dedupeOrders(preparingAcc);
  const dedupedReady = dedupeOrders(readyAcc);
  const dedupedCollected = dedupeOrders(collectedAcc);

  return {
    placed_or_confirmed: dedupedPlaced,
    preparing: dedupedPreparing,
    ready: dedupedReady,
    collected: dedupedCollected,
    all_orders: dedupeOrders([
      ...dedupedPlaced,
      ...dedupedPreparing,
      ...dedupedReady,
      ...dedupedCollected,
    ]),
    stations: mergedMeta.stations,
    prep_load: mergedMeta.prep_load,
    prep_capacity: mergedMeta.prep_capacity,
    unrecognized: false,
    received_keys: topLevelKeys,
  };
}
