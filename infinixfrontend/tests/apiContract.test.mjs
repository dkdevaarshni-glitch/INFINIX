import assert from 'node:assert/strict';
import { createServer } from 'vite';

const storage = new Map();
globalThis.sessionStorage = {
  getItem: (k) => (storage.has(k) ? storage.get(k) : null),
  setItem: (k, v) => storage.set(k, String(v)),
  removeItem: (k) => storage.delete(k),
};

const vite = await createServer({
  root: process.cwd(),
  server: { middlewareMode: true },
  appType: 'custom',
  logLevel: 'silent',
});

try {
  const {
    axiosInstance,
    setAuthSession,
    clearAuthSession,
    createIdempotencyKey,
    setSessionExpiredFlag,
    consumeSessionExpiredFlag,
  } = await vite.ssrLoadModule('/src/services/apiClient.js');
  const { authService } = await vite.ssrLoadModule('/src/services/authService.js');
  const { menuService } = await vite.ssrLoadModule('/src/services/menuService.js');
  const {
    orderService,
    setPendingOrderId,
    getPendingOrderId,
    clearPendingOrderId,
  } = await vite.ssrLoadModule('/src/services/orderService.js');
  const { slotService } = await vite.ssrLoadModule('/src/services/slotService.js');
  const { paymentService } = await vite.ssrLoadModule('/src/services/paymentService.js');
  const { kitchenService } = await vite.ssrLoadModule('/src/services/kitchenService.js');
  const { rescueService } = await vite.ssrLoadModule('/src/services/rescueService.js');
  const { assistantService } = await vite.ssrLoadModule('/src/services/assistantService.js');
  const { adminService } = await vite.ssrLoadModule('/src/services/adminService.js');
  const { bitaService } = await vite.ssrLoadModule('/src/services/bitaService.js');
  const { workloadService } = await vite.ssrLoadModule('/src/services/workloadService.js');
  const { getDefaultRouteForRole } = await vite.ssrLoadModule('/src/context/AuthContext.jsx');
  const { formatPaise } = await vite.ssrLoadModule('/src/utils/currency.js');
  const { formatCountdown, getHoldExpiry, getRemainingMs } =
    await vite.ssrLoadModule('/src/utils/dateTime.js');
  const { extractAlternativeSlots } = await vite.ssrLoadModule('/src/utils/errorHandler.js');
  const { normalizeKitchenBoard } = await vite.ssrLoadModule('/src/utils/kitchenBoard.js');

  let paymentMode = 'SUCCESS';
  let orderStatusOnVerify = 'CONFIRMED';
  const recordedRequests = [];

  axiosInstance.defaults.adapter = async (config) => {
    recordedRequests.push({
      method: config.method.toUpperCase(),
      url: config.url,
      params: config.params,
      data: config.data ? JSON.parse(config.data) : undefined,
      headers: {
        Authorization: config.headers?.Authorization,
        'Idempotency-Key': config.headers?.['Idempotency-Key'],
      },
    });

    if (config.url === '/auth/login') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: {
          access_token: 'jwt_test_token',
          role: 'STUDENT',
          user: { id: '1', name: 'Student', email: 'student01@demo.local' },
        },
      };
    }

    if (config.url === '/menu') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: [
          {
            id: 'item_1',
            name: 'Dosa',
            category: 'South Indian',
            price_paise: 2500,
            stock_available: 10,
            is_available: true,
            cook_to_order: true,
          },
        ],
      };
    }

    if (config.url === '/orders' && config.method === 'post') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: { id: 'order_1', status: 'PLACED', total_paise: 5000, items: [] },
      };
    }

    if (config.url === '/orders' && config.method === 'get') {
      return { status: 200, statusText: 'OK', headers: {}, config, data: [] };
    }

    if (config.url === '/orders/order_1') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data:
          orderStatusOnVerify === 'CONFIRMED'
            ? { id: 'order_1', status: 'CONFIRMED', token: { token_no: 'S001', qr: 'qr-data' } }
            : { id: 'order_1', status: orderStatusOnVerify },
      };
    }

    if (config.url === '/slots') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: [
          {
            id: 'slot_1',
            starts_at: '2026-12-18T06:30:00Z',
            ends_at: '2026-12-18T06:34:00Z',
            capacity: 25,
            booked: 10,
            remaining: 15,
            is_exceptional_final: false,
          },
          {
            id: 'slot_2',
            starts_at: '2026-12-18T06:34:00Z',
            ends_at: '2026-12-18T06:38:00Z',
            capacity: 25,
            booked: 21,
            remaining: 4,
            is_exceptional_final: false,
          },
        ],
      };
    }

    if (config.url === '/orders/order_1/book-slot') {
      const err = new Error('Slot full');
      err.isAxiosError = true;
      err.config = config;
      err.response = {
        status: 409,
        data: {
          error: {
            code: 'SLOT_FULL',
            message: 'The selected slot is full.',
            details: { alternatives: [{ id: 'slot_2', remaining: 4 }] },
            request_id: 'r_1',
          },
        },
      };
      throw err;
    }

    if (config.url === '/payments') {
      if (paymentMode === 'TIMEOUT') {
        const err = new Error('timeout of 15000ms exceeded');
        err.isAxiosError = true;
        err.code = 'ECONNABORTED';
        err.config = config;
        throw err;
      }
      if (paymentMode !== 'SUCCESS') {
        return {
          status: 200,
          statusText: 'OK',
          headers: {},
          config,
          data: {
            payment_id: 'payment_fail_1',
            status: paymentMode,
            message: `Mock payment returned ${paymentMode}.`,
          },
        };
      }
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: {
          payment_id: 'payment_1',
          status: 'SUCCESS',
          provider: 'MOCK',
          token: { token_no: 'S001', qr: 'qr-data' },
        },
      };
    }

    if (config.url === '/kitchen/board') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: {
          PLACED: [{ id: 'ord_p1', status: 'PLACED' }],
          CONFIRMED: [{ id: 'ord_c1', status: 'CONFIRMED' }],
          PREPARING: [],
          READY: [],
        },
      };
    }

    if (config.url === '/kitchen/orders/order_1/status') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: { id: 'order_1', status: 'PREPARING' },
      };
    }

    if (config.url === '/rescue/offers') {
      return { status: 200, statusText: 'OK', headers: {}, config, data: [] };
    }

    if (config.url === '/rescue/offers/res_1/claim') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: { claim_id: 'claim_1', status: 'CLAIMED' },
      };
    }

    if (config.url === '/assistant/chat') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: {
          reply: 'Options',
          pending_action: { id: 'act_1', tool: 'create_order', summary: 'Order' },
        },
      };
    }

    if (config.url === '/assistant/actions/act_1/confirm') {
      return { status: 200, statusText: 'OK', headers: {}, config, data: { status: 'CONFIRMED' } };
    }

    if (config.url === '/assistant/actions/act_1/cancel') {
      return { status: 200, statusText: 'OK', headers: {}, config, data: { status: 'CANCELLED' } };
    }

    if (config.url === '/admin/analytics/summary') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: { label: 'SIMULATED', baseline: {}, smart: {} },
      };
    }

    if (config.url === '/admin/config') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: { slot_minutes: 4, counters: 3, handover_min: 1, offline_pct: 20 },
      };
    }

    throw new Error(`Unhandled test URL: ${config.url}`);
  };

  // 1. Utilities & Post-login role routes
  assert.equal(formatPaise(2500), '₹25.00');
  assert.equal(formatCountdown(300000), '05:00');
  assert.equal(getRemainingMs('2020-01-01T00:00:00Z'), 0);
  assert.equal(getDefaultRouteForRole('STUDENT'), '/menu');
  assert.equal(getDefaultRouteForRole('STAFF'), '/menu');
  assert.equal(getDefaultRouteForRole('KITCHEN'), '/kitchen');
  assert.equal(getDefaultRouteForRole('ADMIN'), '/admin');

  // Hold expiry field resolution across all 5 supported names & none-found case
  assert.equal(
    getHoldExpiry({
      reservation: { expires_at: '2026-12-18T08:01:00Z' },
      slot_reservation: { expires_at: '2026-12-18T08:02:00Z' },
    }),
    '2026-12-18T08:01:00Z'
  );
  assert.equal(
    getHoldExpiry({
      slot_reservation: { expires_at: '2026-12-18T08:02:00Z' },
      reservation_expires_at: '2026-12-18T08:03:00Z',
    }),
    '2026-12-18T08:02:00Z'
  );
  assert.equal(
    getHoldExpiry({
      reservation_expires_at: '2026-12-18T08:03:00Z',
      hold_expires_at: '2026-12-18T08:04:00Z',
    }),
    '2026-12-18T08:03:00Z'
  );
  assert.equal(
    getHoldExpiry({
      hold_expires_at: '2026-12-18T08:04:00Z',
      expires_at: '2026-12-18T08:05:00Z',
    }),
    '2026-12-18T08:04:00Z'
  );
  assert.equal(
    getHoldExpiry({ expires_at: '2026-12-18T08:05:00Z' }),
    '2026-12-18T08:05:00Z'
  );
  assert.equal(getHoldExpiry({ id: 'ord_no_exp', status: 'SLOT_HELD' }), null);
  assert.equal(getHoldExpiry(null), null);

  // Session expired flag & pending order helpers
  setSessionExpiredFlag();
  assert.equal(consumeSessionExpiredFlag(), true);
  assert.equal(consumeSessionExpiredFlag(), false);

  setPendingOrderId('order_1');
  assert.equal(getPendingOrderId(), 'order_1');
  clearPendingOrderId();
  assert.equal(getPendingOrderId(), null);

  // 2. Auth & JWT injection
  const loginRes = await authService.login({ email: 'student01@demo.local', password: 'demo123' });
  setAuthSession(loginRes.access_token, { role: loginRes.role, user: loginRes.user });

  await menuService.getMenu();
  assert.equal(recordedRequests.at(-1).headers.Authorization, 'Bearer jwt_test_token');

  // 3. Idempotency & Contract Shapes
  const idemOrder = createIdempotencyKey();
  await orderService.createOrder({ items: [{ item_id: 'item_1', qty: 2 }] }, idemOrder);
  assert.equal(recordedRequests.at(-1).headers['Idempotency-Key'], idemOrder);
  assert.deepEqual(recordedRequests.at(-1).data, { items: [{ item_id: 'item_1', qty: 2 }] });

  await orderService.getOrders();
  await orderService.getOrderById('order_1');
  const loadedSlots = await slotService.getSlots('STAFF');
  assert.deepEqual(recordedRequests.at(-1).params, { lane: 'STAFF' });

  // 4. SLOT_FULL alternatives parsing (multiple keys & IDs-only matching)
  await assert.rejects(
    () => orderService.bookSlot('order_1', { slot_id: 'slot_1' }, 'idem-slot-1'),
    (err) => err.code === 'SLOT_FULL' && err.details?.alternatives?.[0]?.id === 'slot_2'
  );

  const fullObjAlts = extractAlternativeSlots(
    {
      alternative_slots: [
        {
          id: 'slot_9',
          starts_at: '2026-12-18T06:40:00Z',
          ends_at: '2026-12-18T06:44:00Z',
          remaining: 5,
          capacity: 20,
        },
      ],
    },
    loadedSlots
  );
  assert.equal(fullObjAlts.length, 1);
  assert.equal(fullObjAlts[0].id, 'slot_9');

  const idOnlyAlts = extractAlternativeSlots({ suggested_slots: ['slot_2', 'slot_missing'] }, loadedSlots);
  assert.equal(idOnlyAlts.length, 1);
  assert.equal(idOnlyAlts[0].id, 'slot_2');
  assert.equal(idOnlyAlts[0].starts_at, '2026-12-18T06:34:00Z');

  const alternateKeyAlts = extractAlternativeSlots({ alternate_slots: [{ slot_id: 'slot_1' }] }, loadedSlots);
  assert.equal(alternateKeyAlts.length, 1);
  assert.equal(alternateKeyAlts[0].id, 'slot_1');

  const suggestionsKeyAlts = extractAlternativeSlots({ suggestions: ['slot_1', 'slot_2'] }, loadedSlots);
  assert.equal(suggestionsKeyAlts.length, 2);

  // 5. Payment status handling (SUCCESS, FAILED -> new key, PENDING -> verify CONFIRMED, TIMEOUT -> reuse same key)
  paymentMode = 'SUCCESS';
  orderStatusOnVerify = 'CONFIRMED';
  const paySuccess = await paymentService.executeAndVerifyPayment({
    orderId: 'order_1',
    idempotencyKey: 'idem-pay-success',
  });
  assert.equal(paySuccess.outcome, 'PAID');
  assert.equal(paySuccess.nextIdempotencyKey, null);

  paymentMode = 'FAILED';
  const payFail = await paymentService.executeAndVerifyPayment({
    orderId: 'order_1',
    idempotencyKey: 'idem-pay-fail',
  });
  assert.equal(payFail.outcome, 'DEFINITE_FAILURE');
  assert.equal(payFail.nextIdempotencyKey, null); // Definite failure resets key so retry uses new key

  paymentMode = 'PENDING';
  orderStatusOnVerify = 'CONFIRMED';
  const payPendingConfirmed = await paymentService.executeAndVerifyPayment({
    orderId: 'order_1',
    idempotencyKey: 'idem-pay-pending-1',
  });
  assert.equal(payPendingConfirmed.outcome, 'PAID');
  assert.equal(payPendingConfirmed.order.status, 'CONFIRMED');
  assert.equal(payPendingConfirmed.paymentResult.token.token_no, 'S001');

  paymentMode = 'PENDING';
  orderStatusOnVerify = 'SLOT_HELD';
  const payPendingHold = await paymentService.executeAndVerifyPayment({
    orderId: 'order_1',
    idempotencyKey: 'idem-pay-pending-2',
  });
  assert.equal(payPendingHold.outcome, 'UNCERTAIN_RETRYABLE');
  assert.equal(payPendingHold.nextIdempotencyKey, 'idem-pay-pending-2');

  paymentMode = 'TIMEOUT';
  orderStatusOnVerify = 'SLOT_HELD';
  const payTimeout = await paymentService.executeAndVerifyPayment({
    orderId: 'order_1',
    idempotencyKey: 'idem-pay-timeout',
  });
  assert.equal(payTimeout.outcome, 'UNCERTAIN_RETRYABLE');
  assert.equal(payTimeout.nextIdempotencyKey, 'idem-pay-timeout');

  paymentMode = 'SUCCESS';
  orderStatusOnVerify = 'CONFIRMED';
  const payRes = await paymentService.processPayment(
    { order_id: 'order_1', method: 'MOCK' },
    payTimeout.nextIdempotencyKey
  );
  assert.equal(payRes.status, 'SUCCESS');
  assert.equal(payRes.provider, 'MOCK');
  assert.equal(recordedRequests.at(-1).headers['Idempotency-Key'], 'idem-pay-timeout');

  // 6. Kitchen board normalization across all accepted shapes
  // (a) Separate PLACED and CONFIRMED lists merged & deduped
  const mergedBoard = normalizeKitchenBoard({
    PLACED: [{ id: 'o1', status: 'PLACED' }, { id: 'o_shared', status: 'PLACED' }],
    CONFIRMED: [{ id: 'o2', status: 'CONFIRMED' }, { id: 'o_shared', status: 'CONFIRMED' }],
    preparing: [{ id: 'o3', status: 'PREPARING' }],
    ready: [{ id: 'o4', status: 'READY' }],
    stations: [{ id: 'st1', name: 'Dosa Counter', load: 3, capacity: 5 }],
  });
  assert.equal(mergedBoard.unrecognized, false);
  assert.deepEqual(
    mergedBoard.placed_or_confirmed.map((o) => o.id),
    ['o1', 'o_shared', 'o2']
  );
  assert.equal(mergedBoard.preparing.length, 1);
  assert.equal(mergedBoard.ready.length, 1);
  assert.equal(mergedBoard.stations[0].name, 'Dosa Counter');

  // (b) Nested under columns or board
  const nestedBoard = normalizeKitchenBoard({
    columns: {
      placed_or_confirmed: [{ id: 'n1', status: 'CONFIRMED' }],
      PREPARING: [{ id: 'n2', status: 'PREPARING' }],
      Ready: [],
      Collected: [{ id: 'n3', status: 'COLLECTED' }],
    },
  });
  assert.equal(nestedBoard.unrecognized, false);
  assert.equal(nestedBoard.placed_or_confirmed[0].id, 'n1');
  assert.equal(nestedBoard.collected[0].id, 'n3');

  // (c) Flat array of orders grouped by status
  const flatBoard = normalizeKitchenBoard([
    { id: 'f1', status: 'PLACED' },
    { id: 'f2', status: 'CONFIRMED' },
    { id: 'f3', status: 'PREPARING' },
    { id: 'f4', status: 'READY' },
    { id: 'f5', status: 'COLLECTED' },
  ]);
  assert.equal(flatBoard.unrecognized, false);
  assert.equal(flatBoard.placed_or_confirmed.length, 2);
  assert.equal(flatBoard.preparing.length, 1);
  assert.equal(flatBoard.ready.length, 1);
  assert.equal(flatBoard.collected.length, 1);

  // (d) Wrapped under { orders: [...] }
  const ordersWrapped = normalizeKitchenBoard({
    orders: [
      { id: 'w1', status: 'PLACED' },
      { id: 'w2', status: 'CONFIRMED' },
      { id: 'w3', status: 'PREPARING' },
    ],
    prep_load: 8,
    prep_capacity: 20,
  });
  assert.equal(ordersWrapped.unrecognized, false);
  assert.equal(ordersWrapped.placed_or_confirmed.length, 2);
  assert.equal(ordersWrapped.preparing.length, 1);
  assert.equal(ordersWrapped.prep_load, 8);
  assert.equal(ordersWrapped.prep_capacity, 20);

  // (e) Wrapped under { data: { PLACED: [...], CONFIRMED: [...] } }
  const dataWrapped = normalizeKitchenBoard({
    data: {
      PLACED: [{ id: 'd1', status: 'PLACED' }],
      CONFIRMED: [{ id: 'd2', status: 'CONFIRMED' }],
      PREPARING: [],
      READY: [],
      stations: [{ id: 's1', name: 'Grill', load: 2, capacity: 4 }],
    },
  });
  assert.equal(dataWrapped.unrecognized, false);
  assert.equal(dataWrapped.placed_or_confirmed.length, 2);
  assert.equal(dataWrapped.stations[0].name, 'Grill');

  // (f) Wrapped under { groups: { ... } }
  const groupsWrapped = normalizeKitchenBoard({
    groups: {
      placed_or_confirmed: [{ id: 'g1', status: 'CONFIRMED' }],
      ready: [{ id: 'g2', status: 'READY' }],
    },
  });
  assert.equal(groupsWrapped.unrecognized, false);
  assert.equal(groupsWrapped.placed_or_confirmed[0].id, 'g1');
  assert.equal(groupsWrapped.ready[0].id, 'g2');

  // (g) Unrecognized non-empty shape
  const badBoard = normalizeKitchenBoard({ foo: [], bar: 'baz' });
  assert.equal(badBoard.unrecognized, true);
  assert.deepEqual(badBoard.received_keys, ['foo', 'bar']);

  // 7. Remaining services + workload integration with merged PLACED/CONFIRMED board
  await kitchenService.getBoard();
  await kitchenService.updateOrderStatus('order_1', 'PREPARING');
  await rescueService.getOffers();
  await rescueService.claimOffer('res_1', 'idem-res-1');
  await assistantService.sendMessage('Suggest food under 50 rupees');
  await assistantService.confirmAction('act_1');
  await assistantService.cancelAction('act_1');
  await adminService.getAnalyticsSummary();
  await adminService.getConfig();
  await adminService.updateConfig({
    slot_minutes: 5,
    counters: 3,
    handover_min: 1,
    offline_pct: 20,
  });

  const planner = await bitaService.getPlannerContext({ lane: 'STUDENT', deadlineTime: '13:00' });
  assert.equal(planner.bita_supported, false);

  const snap = await workloadService.getOperationalSnapshot({
    includeKitchen: true,
    includeConfig: true,
  });
  assert.equal(snap.queues.student.lane, 'STUDENT');
  assert.equal(snap.queues.staff.lane, 'STAFF');
  assert.equal(snap.counter_capacity.theoretical_per_slot, 12);
  assert.equal(snap.kitchen_workload.counts.confirmed, 2);

  clearAuthSession();
  console.log('API_CONTRACT_TESTS_PASSED');
} finally {
  await vite.close();
}
