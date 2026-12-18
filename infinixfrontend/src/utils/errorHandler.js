/**
 * Normalizes any thrown error into the SmartCanteen error shape:
 * { code, message, details, request_id, status }
 */
export function normalizeApiError(error) {
  if (error && typeof error === 'object' && 'code' in error && 'message' in error && !error.isAxiosError) {
    return {
      code: error.code || 'UNKNOWN_ERROR',
      message: error.message || 'An unexpected error occurred.',
      details: error.details || {},
      request_id: error.request_id || null,
      status: error.status ?? null,
    };
  }

  const response = error?.response;
  const payload = response?.data;

  if (payload && typeof payload === 'object' && payload.error) {
    return {
      code: payload.error.code || 'API_ERROR',
      message: payload.error.message || 'Request failed.',
      details: payload.error.details || {},
      request_id: payload.error.request_id || null,
      status: response?.status ?? null,
    };
  }

  if (error?.code === 'ECONNABORTED') {
    return {
      code: 'TIMEOUT',
      message: 'The request timed out while contacting the SmartCanteen server.',
      details: {},
      request_id: null,
      status: null,
    };
  }

  if (!response) {
    return {
      code: 'NETWORK_ERROR',
      message: 'Cannot reach the SmartCanteen server. Check your connection or backend availability.',
      details: {},
      request_id: null,
      status: null,
    };
  }

  return {
    code: `HTTP_${response.status}`,
    message: typeof payload?.detail === 'string' ? payload.detail : `Request failed with status ${response.status}.`,
    details: payload?.details || {},
    request_id: payload?.request_id || null,
    status: response.status,
  };
}

export function getErrorMessage(error, fallback = 'Something went wrong. Please try again.') {
  const normalized = normalizeApiError(error);
  return normalized.message || fallback;
}

const ALTERNATIVE_SLOT_KEYS = [
  'alternatives',
  'alternative_slots',
  'alternate_slots',
  'suggested_slots',
  'suggestions',
];

/**
 * Extracts alternative slot objects from SLOT_FULL error `details`.
 * Supports full slot objects or slot ID strings matched against freshly loaded `/slots`.
 * Never invents slots that are neither provided as objects nor found in `loadedSlots`.
 */
export function extractAlternativeSlots(details, loadedSlots = []) {
  if (!details || typeof details !== 'object') {
    return [];
  }

  let rawList = null;
  for (const key of ALTERNATIVE_SLOT_KEYS) {
    if (Array.isArray(details[key]) && details[key].length > 0) {
      rawList = details[key];
      break;
    }
  }

  if (!rawList) {
    return [];
  }

  const slotsById = new Map(
    (Array.isArray(loadedSlots) ? loadedSlots : [])
      .filter((s) => s && typeof s === 'object' && s.id)
      .map((s) => [String(s.id), s])
  );

  const seen = new Set();
  const resolved = [];

  for (const entry of rawList) {
    if (typeof entry === 'string') {
      const matched = slotsById.get(entry);
      if (matched && !seen.has(matched.id)) {
        seen.add(matched.id);
        resolved.push(matched);
      }
      continue;
    }

    if (entry && typeof entry === 'object') {
      const entryId = entry.id ?? entry.slot_id;
      if (entry.starts_at && entry.ends_at && entryId) {
        const normalizedObj = entry.id ? entry : { ...entry, id: entryId };
        if (!seen.has(normalizedObj.id)) {
          seen.add(normalizedObj.id);
          resolved.push(normalizedObj);
        }
      } else if (entryId && slotsById.has(String(entryId))) {
        const matched = slotsById.get(String(entryId));
        if (!seen.has(matched.id)) {
          seen.add(matched.id);
          resolved.push(matched);
        }
      }
    }
  }

  return resolved;
}
