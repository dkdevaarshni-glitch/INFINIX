import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  CreditCard,
  Loader2,
  RefreshCw,
  ShoppingCart,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { useCart } from '../context/CartContext';
import { useToast } from '../components/common/Toast';
import { createIdempotencyKey } from '../services/apiClient';
import {
  clearPendingOrderId,
  getPendingOrderId,
  orderService,
  setPendingOrderId,
} from '../services/orderService';
import { slotService } from '../services/slotService';
import { paymentService } from '../services/paymentService';
import { formatPaise } from '../utils/currency';
import {
  formatCountdown,
  formatLocalTime,
  getHoldExpiry,
  getRemainingMs,
} from '../utils/dateTime';
import { extractAlternativeSlots } from '../utils/errorHandler';
import { SlotCard } from '../components/slots/SlotCard';
import { TokenQR } from '../components/orders/TokenQR';
import { StatusBadge } from '../components/common/StatusBadge';
import { MockBadge } from '../components/common/MockBadge';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { EmptyState } from '../components/common/EmptyState';

export function CheckoutPage() {
  const { role } = useAuth();
  const { items: cartItems, totalPaise, clearCart } = useCart();
  const { showToast } = useToast();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  const defaultLane = role === 'STAFF' ? 'STAFF' : 'STUDENT';
  const [lane, setLane] = useState(defaultLane);

  const [order, setOrder] = useState(null);
  const [resumingOrder, setResumingOrder] = useState(false);
  const [resumeError, setResumeError] = useState(null);
  const [pendingConflictOrder, setPendingConflictOrder] = useState(null);
  const [slots, setSlots] = useState([]);
  const [slotsLoading, setSlotsLoading] = useState(false);
  const [slotsError, setSlotsError] = useState(null);
  const [selectedSlotId, setSelectedSlotId] = useState(null);

  const [alternativeSlots, setAlternativeSlots] = useState([]);
  const [bookingError, setBookingError] = useState(null);
  const [orderError, setOrderError] = useState(null);
  const [paymentError, setPaymentError] = useState(null);

  const [reservation, setReservation] = useState(null);
  const [holdTotalMs, setHoldTotalMs] = useState(5 * 60 * 1000);
  const [remainingMs, setRemainingMs] = useState(0);
  const [reservationExpired, setReservationExpired] = useState(false);

  const [paymentResult, setPaymentResult] = useState(null);

  const [creatingOrder, setCreatingOrder] = useState(false);
  const [bookingSlot, setBookingSlot] = useState(false);
  const [paying, setPaying] = useState(false);
  const [verifyingPayment, setVerifyingPayment] = useState(false);
  const [hasRetryKey, setHasRetryKey] = useState(false);

  // Logical-operation idempotency keys (reused on retry of the same operation)
  const orderIdemKeyRef = useRef(null);
  const slotIdemKeyRef = useRef(null);
  const slotIdemTargetRef = useRef(null);
  const paymentIdemKeyRef = useRef(null);

  const loadSlots = useCallback(async (targetLane) => {
    setSlotsLoading(true);
    setSlotsError(null);
    try {
      const data = await slotService.getSlots(targetLane);
      const list = Array.isArray(data) ? data : [];
      setSlots(list);
      return list;
    } catch (err) {
      setSlotsError(err);
      return null;
    } finally {
      setSlotsLoading(false);
    }
  }, []);

  const resumeCheckedRef = useRef(false);

  const applyResumedOrder = useCallback(
    (fetched) => {
      const status = String(fetched?.status || '').toUpperCase();

      if (status === 'PLACED') {
        if (fetched.lane) setLane(fetched.lane);
        setOrder(fetched);
        setReservation(null);
        setReservationExpired(false);
        return;
      }

      if (status === 'SLOT_HELD') {
        if (fetched.lane) setLane(fetched.lane);
        const expiresAt = getHoldExpiry(fetched);
        const ms = getRemainingMs(expiresAt);
        setOrder(fetched);
        if (expiresAt && ms > 0) {
          setHoldTotalMs(ms);
          setRemainingMs(ms);
          setReservation(
            fetched.reservation
              ? { ...fetched.reservation, expires_at: expiresAt }
              : {
                  reservation_id: fetched.reservation_id || 'resumed',
                  status: 'HELD',
                  expires_at: expiresAt,
                  slot: fetched.slot || null,
                }
          );
          setReservationExpired(false);
        } else {
          setReservation(null);
          setReservationExpired(true);
        }
        return;
      }

      if (['CONFIRMED', 'PREPARING', 'READY', 'COLLECTED'].includes(status)) {
        clearPendingOrderId();
        navigate(`/orders/${encodeURIComponent(fetched.id)}`, { replace: true });
        return;
      }

      clearPendingOrderId();
      setOrder(null);
    },
    [navigate]
  );

  const resumePendingOrder = useCallback(
    async (pendingId, { hasCartItems = false, isExplicitResume = false } = {}) => {
      if (!pendingId) return;
      setResumingOrder(true);
      setResumeError(null);
      try {
        const fetched = await orderService.getOrderById(pendingId);
        const status = String(fetched?.status || '').toUpperCase();

        if (!isExplicitResume && hasCartItems) {
          if (status === 'PLACED' || status === 'SLOT_HELD') {
            setPendingConflictOrder(fetched);
            return;
          }
          // Confirmed or terminal order does not block starting a new order from cart
          clearPendingOrderId();
          setPendingConflictOrder(null);
          return;
        }

        applyResumedOrder(fetched);
      } catch (err) {
        if (err?.code === 'NETWORK_ERROR' || err?.code === 'TIMEOUT') {
          setResumeError(err);
        } else {
          clearPendingOrderId();
        }
      } finally {
        setResumingOrder(false);
      }
    },
    [applyResumedOrder]
  );

  useEffect(() => {
    if (resumeCheckedRef.current || order) return;
    const explicitOrderId = searchParams.get('order_id');
    const savedId = explicitOrderId || getPendingOrderId();
    if (savedId) {
      resumeCheckedRef.current = true;
      if (explicitOrderId) {
        setPendingOrderId(explicitOrderId);
      }
      resumePendingOrder(savedId, {
        hasCartItems: cartItems.length > 0,
        isExplicitResume: Boolean(explicitOrderId),
      });
    }
  }, [order, cartItems.length, searchParams, resumePendingOrder]);

  const handleContinuePendingOrder = () => {
    if (!pendingConflictOrder) return;
    const toResume = pendingConflictOrder;
    setPendingConflictOrder(null);
    applyResumedOrder(toResume);
  };

  const handleStartNewOrderWithCart = () => {
    clearPendingOrderId();
    setPendingConflictOrder(null);
    setResumeError(null);
  };

  useEffect(() => {
    if (order && !paymentResult) {
      loadSlots(lane);
    }
  }, [order, lane, paymentResult, loadSlots]);

  // Countdown driven strictly by backend reservation.expires_at
  useEffect(() => {
    if (!reservation?.expires_at || paymentResult) {
      return undefined;
    }

    const updateTimer = () => {
      const ms = getRemainingMs(reservation.expires_at);
      setRemainingMs(ms);
      if (ms <= 0) {
        setReservationExpired(true);
        setReservation(null);
        setSelectedSlotId(null);
        loadSlots(lane);
        if (order?.id) {
          orderService.getOrderById(order.id).then(setOrder).catch(() => {});
        }
      }
    };

    updateTimer();
    const interval = setInterval(updateTimer, 1000);
    return () => clearInterval(interval);
  }, [reservation, paymentResult, lane, loadSlots, order?.id]);

  const handlePlaceOrder = async () => {
    if (creatingOrder || cartItems.length === 0) return;
    setOrderError(null);
    setCreatingOrder(true);

    if (!orderIdemKeyRef.current) {
      orderIdemKeyRef.current = createIdempotencyKey();
    }

    try {
      const payload = {
        items: cartItems.map((ci) => ({ item_id: ci.item_id, qty: ci.qty })),
      };
      const created = await orderService.createOrder(payload, orderIdemKeyRef.current);
      setOrder(created);
      setPendingOrderId(created.id);
      orderIdemKeyRef.current = null;
      clearCart();
      showToast({
        type: 'success',
        title: 'Order placed',
        message: `Order ${created.id} created. Now select a pickup slot.`,
      });
    } catch (err) {
      setOrderError(err);
      if (err?.code && err.code !== 'NETWORK_ERROR' && err.code !== 'TIMEOUT') {
        orderIdemKeyRef.current = null;
      }
    } finally {
      setCreatingOrder(false);
    }
  };

  const handleBookSlot = async (slotIdToBook = selectedSlotId) => {
    if (!order || !slotIdToBook || bookingSlot) return;
    setBookingError(null);
    setAlternativeSlots([]);
    setReservationExpired(false);
    setBookingSlot(true);

    if (!slotIdemKeyRef.current || slotIdemTargetRef.current !== slotIdToBook) {
      slotIdemKeyRef.current = createIdempotencyKey();
      slotIdemTargetRef.current = slotIdToBook;
    }

    try {
      const res = await orderService.bookSlot(
        order.id,
        { slot_id: slotIdToBook },
        slotIdemKeyRef.current
      );
      slotIdemKeyRef.current = null;
      slotIdemTargetRef.current = null;
      paymentIdemKeyRef.current = null;
      setHasRetryKey(false);
      const ms = getRemainingMs(res.expires_at);
      setHoldTotalMs(ms > 0 ? ms : 5 * 60 * 1000);
      setReservation(res);
      setRemainingMs(ms);
      setOrder((prev) =>
        prev
          ? {
              ...prev,
              status: 'SLOT_HELD',
              slot: res.slot,
              reservation: res,
            }
          : prev
      );
      showToast({
        type: 'success',
        title: 'Slot reserved',
        message: 'Complete mock payment before your hold expires.',
      });
      loadSlots(lane);
    } catch (err) {
      setBookingError(err);
      if (err?.code && err.code !== 'NETWORK_ERROR' && err.code !== 'TIMEOUT') {
        slotIdemKeyRef.current = null;
        slotIdemTargetRef.current = null;
      }
      const freshSlots = (await loadSlots(lane)) || slots;
      if (err?.code === 'SLOT_FULL') {
        const extracted = extractAlternativeSlots(err.details, freshSlots);
        setAlternativeSlots(extracted);
        setSelectedSlotId(null);
      }
    } finally {
      setBookingSlot(false);
    }
  };

  const handleMockPayment = async () => {
    if (!order || !reservation || reservationExpired || paying || verifyingPayment) return;
    if (getRemainingMs(reservation.expires_at) <= 0) {
      setReservationExpired(true);
      setReservation(null);
      paymentIdemKeyRef.current = null;
      setHasRetryKey(false);
      return;
    }

    setPaymentError(null);
    setPaying(true);

    if (!paymentIdemKeyRef.current) {
      paymentIdemKeyRef.current = createIdempotencyKey();
    }

    try {
      const outcome = await paymentService.executeAndVerifyPayment({
        orderId: order.id,
        idempotencyKey: paymentIdemKeyRef.current,
        onBeforeVerify: () => setVerifyingPayment(true),
      });

      paymentIdemKeyRef.current = outcome.nextIdempotencyKey;
      setHasRetryKey(Boolean(outcome.nextIdempotencyKey));

      if (outcome.outcome === 'PAID') {
        const nextOrder = outcome.order
          ? {
              ...outcome.order,
              token: outcome.order.token || outcome.paymentResult?.token || null,
            }
          : {
              ...order,
              token: outcome.paymentResult?.token || order.token || null,
            };

        clearPendingOrderId();
        setOrder(nextOrder);
        setPaymentResult(outcome.paymentResult);
        showToast({
          type: 'success',
          title: 'Payment succeeded',
          message: `Order status: ${nextOrder.status}${
            nextOrder.token?.token_no ? ` · Token ${nextOrder.token.token_no}` : ''
          }`,
        });
        return;
      }

      if (outcome.outcome === 'HOLD_LOST') {
        if (outcome.order) setOrder(outcome.order);
        setReservation(null);
        setReservationExpired(true);
        setPaymentError(outcome.error);
        loadSlots(lane);
        return;
      }

      if (outcome.order) {
        setOrder(outcome.order);
      }
      setPaymentError(outcome.error);
    } finally {
      setPaying(false);
      setVerifyingPayment(false);
    }
  };

  const activeStep = useMemo(() => {
    if (paymentResult) return 6;
    if (reservation && !reservationExpired) return 5;
    if (order && selectedSlotId) return 4;
    if (order) return 3;
    if (creatingOrder) return 2;
    return 1;
  }, [order, selectedSlotId, reservation, reservationExpired, paymentResult, creatingOrder]);

  const countdownPct = useMemo(() => {
    if (!holdTotalMs || holdTotalMs <= 0) return 0;
    return Math.max(0, Math.min(100, Math.round((remainingMs / holdTotalMs) * 100)));
  }, [remainingMs, holdTotalMs]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
            Checkout &amp; Slot Reservation
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Server-verified order creation, kitchen/counter slot hold, and mock payment.
          </p>
        </div>
        {order ? <StatusBadge status={order.status} /> : null}
      </div>

      {/* 6-step Visual Stepper */}
      <nav aria-label="Checkout progress" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-soft">
        <ol className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
          {[
            { num: 1, label: 'Review' },
            { num: 2, label: 'Order' },
            { num: 3, label: 'Slot' },
            { num: 4, label: 'Reserve' },
            { num: 5, label: 'Pay' },
            { num: 6, label: 'Done' },
          ].map((step) => {
            const done = activeStep > step.num;
            const current = activeStep === step.num;
            return (
              <li
                key={step.num}
                aria-current={current ? 'step' : undefined}
                className={`flex items-center gap-2 rounded-xl border px-3 py-2 text-xs font-bold transition-colors ${
                  current
                    ? 'border-violet-600 bg-violet-50 text-violet-900'
                    : done
                    ? 'border-indigo-600 bg-gradient-to-r from-violet-600 to-indigo-600 text-white'
                    : 'border-slate-200 bg-slate-50 text-slate-400'
                }`}
              >
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-black/10 text-[11px] font-bold">
                  {step.num}
                </span>
                <span>{step.label}</span>
              </li>
            );
          })}
        </ol>
      </nav>

      {/* Resume loading / error / conflict choice states */}
      {resumingOrder ? (
        <SkeletonLoader variant="detail" label="Checking unfinished checkout..." />
      ) : null}

      {!resumingOrder && resumeError ? (
        <div className="space-y-3">
          <ErrorMessage
            error={resumeError}
            title="Could not check unfinished order"
            onRetry={() =>
              resumePendingOrder(searchParams.get('order_id') || getPendingOrderId(), {
                hasCartItems: cartItems.length > 0,
                isExplicitResume: Boolean(searchParams.get('order_id')),
              })
            }
          />
          {cartItems.length > 0 && !searchParams.get('order_id') ? (
            <button
              type="button"
              onClick={handleStartNewOrderWithCart}
              className="rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm font-bold text-slate-700 hover:bg-slate-50"
            >
              Start a new order with my cart
            </button>
          ) : null}
        </div>
      ) : null}

      {!resumingOrder && !resumeError && pendingConflictOrder && !order ? (
        <section className="rounded-2xl border border-amber-300 bg-white p-6 shadow-soft">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-lg font-extrabold text-slate-900">
                You have an unpaid order
              </h2>
              <p className="mt-1 text-sm text-slate-600">
                Order <span className="font-mono font-bold text-slate-900">{pendingConflictOrder.id}</span>{' '}
                ({formatPaise(pendingConflictOrder.total_paise)}) is currently{' '}
                <span className="font-bold text-amber-800">{pendingConflictOrder.status}</span>.
              </p>
              <p className="mt-2 text-xs text-slate-500">
                Starting a new order only clears your saved local reference. The earlier order stays on the server and may expire on its own.
              </p>
            </div>
            <StatusBadge status={pendingConflictOrder.status} />
          </div>

          <div className="mt-5 flex flex-wrap gap-3">
            <button
              type="button"
              onClick={handleContinuePendingOrder}
              className="inline-flex min-h-[44px] items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-5 py-2.5 text-sm font-bold text-white shadow-sm hover:opacity-95"
            >
              Continue that order
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={handleStartNewOrderWithCart}
              className="inline-flex min-h-[44px] items-center rounded-xl border border-slate-300 bg-white px-5 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50"
            >
              Start a new order with my cart
            </button>
          </div>
        </section>
      ) : null}

      {/* Step 1-2: Review Cart & Place Order */}
      {!resumingOrder && !resumeError && !pendingConflictOrder && !order ? (
        cartItems.length === 0 ? (
          <EmptyState
            icon={ShoppingCart}
            title="Your draft cart is empty"
            description="Add items from the canteen menu before creating an order."
            action={
              <Link
                to="/menu"
                className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-2.5 text-sm font-bold text-white shadow-sm"
              >
                Browse Menu
                <ArrowRight className="h-4 w-4" aria-hidden="true" />
              </Link>
            }
          />
        ) : (
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-soft">
            <h2 className="text-lg font-bold text-slate-900">1. Review Draft Items</h2>
            <p className="mt-1 text-xs text-slate-500">
              Submitting sends items to the backend to create an order and validate stock.
            </p>

            {orderError ? (
              <div className="mt-4 space-y-3">
                <ErrorMessage error={orderError} title="Could not place order" />
                {orderError.code === 'OUT_OF_STOCK' ? (
                  <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-950">
                    <p className="font-semibold">
                      Stock changed for {orderError.details?.item_name || 'an item'}.
                    </p>
                    <p className="mt-1 text-xs">
                      Please adjust quantities in your cart or return to the menu to pick an available item.
                    </p>
                    <Link
                      to="/menu"
                      className="mt-2 inline-flex items-center gap-1 text-xs font-bold text-violet-700 underline"
                    >
                      Return to Menu
                    </Link>
                  </div>
                ) : null}
              </div>
            ) : null}

            <ul className="mt-4 divide-y divide-slate-200 rounded-xl border border-slate-200 bg-canteen-bg">
              {cartItems.map((ci) => (
                <li key={ci.item_id} className="flex items-center justify-between px-4 py-3 text-sm">
                  <div>
                    <p className="font-bold text-slate-900">
                      {ci.name} × {ci.qty}
                    </p>
                    <p className="text-xs text-slate-500">{formatPaise(ci.price_paise)} each</p>
                  </div>
                  <p className="font-extrabold text-slate-900">
                    {formatPaise(ci.price_paise * ci.qty)}
                  </p>
                </li>
              ))}
            </ul>

            <div className="mt-4 flex items-center justify-between border-t border-slate-200 pt-4">
              <span className="text-base font-bold text-slate-900">Order Total</span>
              <span className="text-xl font-extrabold text-violet-700">
                {formatPaise(totalPaise)}
              </span>
            </div>

            <div className="mt-5 flex flex-wrap gap-3">
              <Link
                to="/menu"
                className="rounded-xl border border-slate-300 px-4 py-3 text-sm font-semibold text-slate-700 hover:bg-slate-50"
              >
                Edit Cart
              </Link>
              <button
                type="button"
                onClick={handlePlaceOrder}
                disabled={creatingOrder}
                className="inline-flex flex-1 items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-5 py-3 text-sm font-bold text-white shadow-sm hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-60"
              >
                {creatingOrder ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    Creating order...
                  </>
                ) : (
                  'Place Order & Choose Pickup Slot'
                )}
              </button>
            </div>
          </section>
        )
      ) : null}

      {/* Step 3-5: Slot Selection, Reservation Countdown & Mock Payment */}
      {order && !paymentResult ? (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
          <div className="space-y-6 lg:col-span-2">
            <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-soft">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="text-lg font-bold text-slate-900">
                    Select Capacity-Verified Pickup Slot
                  </h2>
                  <p className="mt-1 text-xs text-slate-500">
                    Remaining capacity accounts for kitchen prep load, counter handover load, and walk-in queues on the server.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => loadSlots(lane)}
                  disabled={slotsLoading}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-slate-300 px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                >
                  <RefreshCw
                    className={`h-3.5 w-3.5 ${slotsLoading ? 'animate-spin' : ''}`}
                    aria-hidden="true"
                  />
                  Refresh Slots
                </button>
              </div>

              <div className="mt-4 flex flex-wrap items-center gap-2">
                <span className="text-xs font-semibold text-slate-600">Service Queue Lane:</span>
                {['STUDENT', 'STAFF'].map((laneOpt) => (
                  <button
                    key={laneOpt}
                    type="button"
                    disabled={Boolean(reservation) || (laneOpt === 'STAFF' && role === 'STUDENT')}
                    onClick={() => {
                      setLane(laneOpt);
                      setSelectedSlotId(null);
                      setAlternativeSlots([]);
                      setBookingError(null);
                    }}
                    className={`rounded-xl px-3 py-1.5 text-xs font-bold transition-colors ${
                      lane === laneOpt
                        ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white'
                        : 'border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40'
                    }`}
                  >
                    {laneOpt} QUEUE
                  </button>
                ))}
                <span className="rounded-xl border border-dashed border-slate-300 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-500">
                  OFFLINE WALK-IN (Counter Queue)
                </span>
              </div>

              {reservationExpired ? (
                <div
                  role="alert"
                  className="mt-4 flex items-start gap-2.5 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950"
                >
                  <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-700" aria-hidden="true" />
                  <div>
                    <p className="font-bold">Reservation hold inactive</p>
                    <p className="mt-0.5 text-xs">
                      Your slot hold is no longer active. Please reserve a slot again.
                    </p>
                  </div>
                </div>
              ) : null}

              {bookingError ? (
                <div className="mt-4 space-y-3">
                  <ErrorMessage error={bookingError} title="Slot reservation notice" />

                  {bookingError.code === 'OUT_OF_STOCK' ? (
                    <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-950">
                      <p className="font-semibold">
                        Unavailable item: {bookingError.details?.item_name || 'Item out of stock'}
                      </p>
                      <p className="mt-1 text-xs">
                        This order cannot be fulfilled as currently composed. Please return to the menu to adjust items.
                      </p>
                      <Link
                        to="/menu"
                        className="mt-2 inline-flex text-xs font-bold text-violet-700 underline"
                      >
                        Back to Menu
                      </Link>
                    </div>
                  ) : null}

                  {bookingError.code === 'SLOT_FULL' && alternativeSlots.length > 0 ? (
                    <div className="rounded-xl border border-orange-200 bg-orange-50/80 p-4">
                      <h3 className="text-sm font-bold text-orange-950">
                        Backend-Suggested Alternative Slots
                      </h3>
                      <p className="mt-0.5 text-xs text-orange-900">
                        Select an alternative slot below to reserve immediately:
                      </p>
                      <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
                        {alternativeSlots.map((alt) => (
                          <SlotCard
                            key={alt.id}
                            slot={alt}
                            isAlternative
                            isSelected={selectedSlotId === alt.id}
                            disabled={bookingSlot || Boolean(reservation)}
                            onSelect={(s) => {
                              setSelectedSlotId(s.id);
                              handleBookSlot(s.id);
                            }}
                          />
                        ))}
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}

              {slotsLoading ? (
                <div className="mt-4">
                  <SkeletonLoader variant="cards" count={3} label="Fetching pickup slots..." />
                </div>
              ) : null}

              {!slotsLoading && slotsError ? (
                <div className="mt-4">
                  <ErrorMessage
                    error={slotsError}
                    title="Unable to load pickup slots"
                    onRetry={() => loadSlots(lane)}
                  />
                </div>
              ) : null}

              {!slotsLoading && !slotsError && slots.length === 0 ? (
                <div className="mt-4">
                  <EmptyState
                    icon={Clock}
                    title="No pickup slots available"
                    description="Check back shortly or switch lane if permitted."
                  />
                </div>
              ) : null}

              {!slotsLoading && !slotsError && slots.length > 0 ? (
                <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
                  {slots.map((slot) => (
                    <SlotCard
                      key={slot.id}
                      slot={slot}
                      isSelected={selectedSlotId === slot.id || reservation?.slot?.id === slot.id}
                      disabled={Boolean(reservation) || bookingSlot}
                      onSelect={(s) => setSelectedSlotId(s.id)}
                    />
                  ))}
                </div>
              ) : null}

              {!reservation ? (
                <div className="mt-5 flex justify-end">
                  <button
                    type="button"
                    disabled={!selectedSlotId || bookingSlot}
                    onClick={() => handleBookSlot(selectedSlotId)}
                    className="inline-flex min-h-[46px] items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-5 py-2.5 text-sm font-bold text-white shadow-sm hover:opacity-95 disabled:cursor-not-allowed disabled:from-slate-300 disabled:to-slate-300"
                  >
                    {bookingSlot ? (
                      <>
                        <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                        Reserving Slot...
                      </>
                    ) : (
                      'Reserve Selected Slot'
                    )}
                  </button>
                </div>
              ) : null}
            </section>
          </div>

          {/* Right Summary & Mock Payment Card */}
          <aside className="space-y-4">
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
              <h2 className="text-base font-bold text-slate-900">Order Summary</h2>
              <p className="mt-0.5 font-mono text-xs text-slate-500">ID: {order.id}</p>
              <ul className="mt-3 space-y-2 border-t border-slate-200 pt-3 text-sm">
                {(order.items || []).map((item) => (
                  <li key={item.item_id} className="flex justify-between gap-2">
                    <span className="text-slate-700">
                      {item.name || item.item_id} × {item.qty}
                    </span>
                    <span className="font-semibold text-slate-900">
                      {item.price_paise ? formatPaise(item.price_paise * item.qty) : '—'}
                    </span>
                  </li>
                ))}
              </ul>
              <div className="mt-3 flex items-center justify-between border-t border-slate-200 pt-3">
                <span className="text-sm font-bold text-slate-900">Total</span>
                <span className="text-lg font-extrabold text-violet-700">
                  {formatPaise(order.total_paise)}
                </span>
              </div>
            </div>

            {reservation && !reservationExpired ? (
              <div className="rounded-2xl border border-violet-300 bg-white p-5 shadow-soft">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-base font-bold text-slate-900">Complete Payment</h2>
                  <MockBadge />
                </div>

                <div className="mt-3 rounded-xl border border-amber-200 bg-amber-50 p-3.5">
                  <div className="flex items-center justify-between">
                    <p className="text-xs font-semibold text-amber-900">Slot hold expires in</p>
                    <p className="font-mono text-xl font-black text-amber-950">
                      {formatCountdown(remainingMs)}
                    </p>
                  </div>
                  <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-amber-200" aria-hidden="true">
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-amber-500 to-orange-500 transition-all duration-1000"
                      style={{ width: `${countdownPct}%` }}
                    />
                  </div>
                  {reservation.slot?.starts_at ? (
                    <p className="mt-2 text-xs text-amber-900">
                      Held Slot: {formatLocalTime(reservation.slot.starts_at)} –{' '}
                      {formatLocalTime(reservation.slot.ends_at)}
                    </p>
                  ) : null}
                </div>

                <p className="mt-3 text-xs text-slate-600">
                  Backend payment provider: <strong>MOCK PAYMENT</strong>. No external gateway or real money is processed.
                </p>

                {paymentError ? (
                  <div className="mt-3">
                    <ErrorMessage error={paymentError} title="Payment error" />
                  </div>
                ) : null}

                <button
                  type="button"
                  disabled={paying || verifyingPayment || remainingMs <= 0}
                  onClick={handleMockPayment}
                  className="mt-4 flex min-h-[48px] w-full items-center justify-center gap-2 rounded-xl bg-orange-500 px-4 py-3 text-sm font-bold text-white shadow-sm hover:bg-orange-600 disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {verifyingPayment ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                      Verifying order status...
                    </>
                  ) : paying ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                      Processing Mock Payment...
                    </>
                  ) : hasRetryKey ? (
                    <>
                      <CreditCard className="h-4 w-4" aria-hidden="true" />
                      Retry payment · {formatPaise(order.total_paise)} (MOCK PAYMENT)
                    </>
                  ) : (
                    <>
                      <CreditCard className="h-4 w-4" aria-hidden="true" />
                      Pay {formatPaise(order.total_paise)} (MOCK PAYMENT)
                    </>
                  )}
                </button>
              </div>
            ) : null}
          </aside>
        </div>
      ) : null}

      {/* Step 6: Confirmed Token & QR */}
      {order && paymentResult ? (
        <section className="rounded-2xl border border-emerald-200 bg-white p-6 shadow-soft">
          <div className="flex flex-col items-center text-center">
            <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-emerald-100 text-emerald-700">
              <CheckCircle2 className="h-7 w-7" aria-hidden="true" />
            </div>
            <div className="flex flex-wrap items-center justify-center gap-2">
              <h2 className="text-xl font-extrabold text-slate-900">Order Confirmed!</h2>
              <MockBadge label="MOCK PAYMENT VERIFIED" />
            </div>
            <p className="mt-1 text-sm text-slate-600">
              Your order is now queued in the kitchen. Show this token QR at your pickup counter.
            </p>
          </div>

          <div className="mx-auto mt-6 max-w-md">
            <TokenQR token={order.token || paymentResult.token} status={order.status} />
          </div>

          <div className="mt-6 flex flex-wrap justify-center gap-3">
            <Link
              to={`/orders/${order.id}`}
              className="inline-flex min-h-[46px] items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-5 py-2.5 text-sm font-bold text-white shadow-sm hover:opacity-95"
            >
              Track Live Order Status
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Link>
            <Link
              to="/menu"
              className="inline-flex min-h-[46px] items-center rounded-xl border border-slate-300 px-5 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50"
            >
              Back to Menu
            </Link>
          </div>
        </section>
      ) : null}
    </div>
  );
}
