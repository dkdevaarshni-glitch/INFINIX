import { apiClient } from './apiClient';

export const authService = {
  async login({ email, password }) {
    return apiClient.post('/auth/login', { email, password });
  },
};
