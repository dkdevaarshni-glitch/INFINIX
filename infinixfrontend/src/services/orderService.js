import { apiClient } from './apiClient';

export const PENDING_ORDER_STORAGE_KEY = 'smartcanteen_pending_order';

export function getPendingOrderId() {
  if (typeof sessionStorage === 'undefined') return null;
  return sessionStorage.getItem(PENDING_ORDER_STORAGE_KEY) || null;
}

export function setPendingOrderId(orderId) {
  if (typeof sessionStorage === 'undefined') return;
  if (orderId) {
    sessionStorage.setItem(PENDING_ORDER_STORAGE_KEY, String(orderId));
  } else {
    sessionStorage.removeItem(PENDING_ORDER_STORAGE_KEY);
  }
}

export function clearPendingOrderId() {
  if (typeof sessionStorage === 'undefined') return;
  sessionStorage.removeItem(PENDING_ORDER_STORAGE_KEY);
}

export const orderService = {
  async createOrder({ items }, idempotencyKey) {
    return apiClient.post('/orders', { items }, apiClient.withIdempotency(idempotencyKey));
  },

  async getOrders() {
    return apiClient.get('/orders');
  },

  async getOrderById(id) {
    return apiClient.get(`/orders/${encodeURIComponent(id)}`);
  },

  async bookSlot(orderId, { slot_id }, idempotencyKey) {
    return apiClient.post(
      `/orders/${encodeURIComponent(orderId)}/book-slot`,
      { slot_id },
      apiClient.withIdempotency(idempotencyKey)
    );
  },
};
