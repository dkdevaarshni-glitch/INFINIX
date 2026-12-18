import { apiClient } from './apiClient';

export const kitchenService = {
  async getBoard() {
    return apiClient.get('/kitchen/board');
  },

  async updateOrderStatus(orderId, toStatus) {
    return apiClient.post(`/kitchen/orders/${encodeURIComponent(orderId)}/status`, {
      to: toStatus,
    });
  },
};
