import { apiClient } from './apiClient';
import { orderService } from './orderService';

export const DEFINITE_PAYMENT_FAILURES = new Set([
  'FAILED',
  'DECLINED',
  'CANCELLED',
  'ERROR',
]);

const CONFIRMED_OR_LATER = new Set(['CONFIRMED', 'PREPARING', 'READY', 'COLLECTED']);
const TERMINAL_OR_UNHELD = new Set(['PLACED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED']);

export const paymentService = {
  async processPayment({ order_id, method = 'MOCK' }, idempotencyKey) {
    return apiClient.post(
      '/payments',
      { order_id, method },
      apiClient.withIdempotency(idempotencyKey)
    );
  },

  /**
   * Executes a payment attempt and handles definite failures vs. uncertain outcomes
   * (PENDING, unknown status, TIMEOUT, NETWORK_ERROR) by verifying GET /orders/{id}
   * before permitting a retry with the SAME idempotency key.
   */
  async executeAndVerifyPayment({ orderId, idempotencyKey, onBeforeVerify }) {
    let uncertainError = null;

    try {
      const result = await paymentService.processPayment(
        { order_id: orderId, method: 'MOCK' },
        idempotencyKey
      );
      const status = String(result?.status || '').toUpperCase();

      if (status === 'SUCCESS') {
        let refreshedOrder = null;
        try {
          refreshedOrder = await orderService.getOrderById(orderId);
        } catch {
          refreshedOrder = null;
        }
        return {
          outcome: 'PAID',
          paymentResult: result,
          order: refreshedOrder,
          nextIdempotencyKey: null,
        };
      }

      if (DEFINITE_PAYMENT_FAILURES.has(status)) {
        return {
          outcome: 'DEFINITE_FAILURE',
          nextIdempotencyKey: null,
          error: {
            code: `PAYMENT_${status}`,
            message:
              result?.message ||
              result?.error?.message ||
              `Payment ${status.toLowerCase()}. Please try again.`,
            details: result?.details || {},
            request_id: result?.request_id || null,
          },
        };
      }

      // PENDING or unknown non-SUCCESS status: treat as uncertain and verify order
      uncertainError = {
        code: status ? `PAYMENT_${status}` : 'PAYMENT_UNCERTAIN',
        message:
          result?.message ||
          result?.error?.message ||
          `Payment status is ${status || 'UNKNOWN'}. Verified order status with server; you may safely retry.`,
        details: result?.details || {},
        request_id: result?.request_id || null,
      };
    } catch (err) {
      if (err?.code !== 'TIMEOUT' && err?.code !== 'NETWORK_ERROR') {
        return {
          outcome: 'DEFINITE_FAILURE',
          nextIdempotencyKey: null,
          error: err,
        };
      }
      uncertainError = err;
    }

    // Uncertain outcome (PENDING, unknown status, TIMEOUT, NETWORK_ERROR): keep idempotencyKey & verify order
    if (typeof onBeforeVerify === 'function') {
      onBeforeVerify();
    }

    let verifiedOrder = null;
    try {
      verifiedOrder = await orderService.getOrderById(orderId);
    } catch {
      verifiedOrder = null;
    }

    if (verifiedOrder) {
      const verifiedStatus = String(verifiedOrder.status || '').toUpperCase();
      if (CONFIRMED_OR_LATER.has(verifiedStatus) && verifiedOrder.token?.token_no) {
        return {
          outcome: 'PAID',
          paymentResult: {
            status: 'SUCCESS',
            provider: 'MOCK',
            token: verifiedOrder.token,
          },
          order: verifiedOrder,
          nextIdempotencyKey: null,
        };
      }
      if (TERMINAL_OR_UNHELD.has(verifiedStatus)) {
        return {
          outcome: 'HOLD_LOST',
          order: verifiedOrder,
          nextIdempotencyKey: null,
          error: {
            code: 'HOLD_LOST',
            message: 'Your slot hold is no longer active. Please reserve a slot again.',
          },
        };
      }
    }

    return {
      outcome: 'UNCERTAIN_RETRYABLE',
      order: verifiedOrder,
      nextIdempotencyKey: idempotencyKey,
      error: uncertainError,
    };
  },
};
