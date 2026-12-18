import axios from 'axios';
import { normalizeApiError } from '../utils/errorHandler';

const TOKEN_STORAGE_KEY = 'smartcanteen_access_token';
const USER_STORAGE_KEY = 'smartcanteen_user_session';
const PENDING_ORDER_STORAGE_KEY = 'smartcanteen_pending_order';
export const SESSION_EXPIRED_STORAGE_KEY = 'smartcanteen_session_expired';

export const API_BASE_URL =
  import.meta.env?.VITE_API_BASE_URL || '/api/v1';

// In-memory auth token mirrored with sessionStorage
let memoryToken =
  typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(TOKEN_STORAGE_KEY) || null : null;
let unauthorizedHandler = null;

export function getAuthToken() {
  if (!memoryToken && typeof sessionStorage !== 'undefined') {
    memoryToken = sessionStorage.getItem(TOKEN_STORAGE_KEY) || null;
  }
  return memoryToken;
}

export function setAuthSession(token, userSession) {
  memoryToken = token || null;
  if (typeof sessionStorage !== 'undefined') {
    if (token) {
      sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
    if (userSession) {
      sessionStorage.setItem(USER_STORAGE_KEY, JSON.stringify(userSession));
    } else {
      sessionStorage.removeItem(USER_STORAGE_KEY);
    }
  }
}

export function getStoredUserSession() {
  if (typeof sessionStorage === 'undefined') return null;
  try {
    const raw = sessionStorage.getItem(USER_STORAGE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function clearAuthSession() {
  memoryToken = null;
  if (typeof sessionStorage !== 'undefined') {
    sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    sessionStorage.removeItem(USER_STORAGE_KEY);
    sessionStorage.removeItem(PENDING_ORDER_STORAGE_KEY);
  }
}

export function setSessionExpiredFlag() {
  if (typeof sessionStorage !== 'undefined') {
    sessionStorage.setItem(SESSION_EXPIRED_STORAGE_KEY, '1');
  }
}

export function consumeSessionExpiredFlag() {
  if (typeof sessionStorage === 'undefined') return false;
  const flag = sessionStorage.getItem(SESSION_EXPIRED_STORAGE_KEY) === '1';
  if (flag) {
    sessionStorage.removeItem(SESSION_EXPIRED_STORAGE_KEY);
  }
  return flag;
}

export function clearSessionExpiredFlag() {
  if (typeof sessionStorage !== 'undefined') {
    sessionStorage.removeItem(SESSION_EXPIRED_STORAGE_KEY);
  }
}

export function registerUnauthorizedHandler(handler) {
  unauthorizedHandler = handler;
}

export function createIdempotencyKey() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === 'x' ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

export const axiosInstance = axios.create({
  baseURL: API_BASE_URL,
  timeout: 15000,
  headers: {
    'Content-Type': 'application/json',
  },
});

axiosInstance.interceptors.request.use((config) => {
  const token = getAuthToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

axiosInstance.interceptors.response.use(
  (response) => response.data,
  (error) => {
    const normalized = normalizeApiError(error);
    const requestUrl = error?.config?.url || '';
    if (
      normalized.code === 'UNAUTHORIZED' &&
      !requestUrl.includes('/auth/login') &&
      typeof unauthorizedHandler === 'function'
    ) {
      unauthorizedHandler(normalized);
    }
    return Promise.reject(normalized);
  }
);

export const apiClient = {
  get(url, config = {}) {
    return axiosInstance.get(url, config);
  },
  post(url, data = {}, config = {}) {
    return axiosInstance.post(url, data, config);
  },
  patch(url, data = {}, config = {}) {
    return axiosInstance.patch(url, data, config);
  },
  withIdempotency(idempotencyKey) {
    return {
      headers: {
        'Idempotency-Key': idempotencyKey || createIdempotencyKey(),
      },
    };
  },
};
