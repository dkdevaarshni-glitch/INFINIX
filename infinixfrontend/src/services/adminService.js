import { apiClient } from './apiClient';

export const adminService = {
  async getAnalyticsSummary() {
    return apiClient.get('/admin/analytics/summary');
  },

  async getConfig() {
    return apiClient.get('/admin/config');
  },

  async updateConfig(config) {
    return apiClient.patch('/admin/config', config);
  },
};
