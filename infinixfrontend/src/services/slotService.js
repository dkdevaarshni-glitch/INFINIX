import { apiClient } from './apiClient';

export const slotService = {
  async getSlots(lane = 'STUDENT') {
    return apiClient.get('/slots', { params: { lane } });
  },
};
