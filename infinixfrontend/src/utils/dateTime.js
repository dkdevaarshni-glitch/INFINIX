/**
 * Formats a backend UTC ISO-8601 timestamp into the user's local time (HH:MM AM/PM).
 * Never mutates or reinterprets the original timestamp sent back to the backend.
 */
export function formatLocalTime(isoString) {
  if (!isoString) return '—';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat(undefined, {
    hour: '2-digit',
    minute: '2-digit',
  }).format(date);
}

/**
 * Formats a backend UTC ISO-8601 timestamp into local date and time.
 */
export function formatLocalDateTime(isoString) {
  if (!isoString) return '—';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date);
}

/**
 * Computes remaining milliseconds from a backend UTC ISO-8601 expiration timestamp.
 */
export function getRemainingMs(expiresAtIso) {
  if (!expiresAtIso) return 0;
  const target = Date.parse(expiresAtIso);
  if (Number.isNaN(target)) return 0;
  return Math.max(0, target - Date.now());
}

/**
 * Extracts the authoritative backend hold-expiry ISO-8601 timestamp from an order object.
 * Never rewrites or invents a timestamp.
 */
export function getHoldExpiry(order) {
  if (!order || typeof order !== 'object') return null;
  const candidates = [
    order.reservation?.expires_at,
    order.slot_reservation?.expires_at,
    order.reservation_expires_at,
    order.hold_expires_at,
    order.expires_at,
  ];
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim() && !Number.isNaN(Date.parse(candidate))) {
      return candidate;
    }
  }
  return null;
}

/**
 * Formats milliseconds into MM:SS countdown display.
 */
export function formatCountdown(ms) {
  const totalSeconds = Math.max(0, Math.ceil(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}
