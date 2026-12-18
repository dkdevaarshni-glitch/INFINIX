/**
 * Formats integer paise from the backend into Indian Rupee display string.
 * Example: 2500 -> "₹25.00"
 * Never sends rupee values back to the backend.
 */
export function formatPaise(paise) {
  const safePaise = Number.isFinite(Number(paise)) ? Number(paise) : 0;
  const rupees = safePaise / 100;
  return `₹${rupees.toFixed(2)}`;
}
