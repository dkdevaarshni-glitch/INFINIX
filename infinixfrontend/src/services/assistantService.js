import { apiClient } from './apiClient';

export const assistantService = {
  async sendMessage(message) {
    return apiClient.post('/assistant/chat', { message });
  },

  async confirmAction(actionId) {
    return apiClient.post(`/assistant/actions/${encodeURIComponent(actionId)}/confirm`);
  },

  async cancelAction(actionId) {
    return apiClient.post(`/assistant/actions/${encodeURIComponent(actionId)}/cancel`);
  },
};
