import { apiClient } from './apiClient';

export const menuService = {
  async getMenu() {
    return apiClient.get('/menu');
  },
};
