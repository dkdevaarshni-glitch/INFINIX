import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowRight,
  CalendarClock,
  ClipboardList,
  Clock,
  Leaf,
  Plus,
  RefreshCw,
  ShoppingBag,
  Sparkles,
  Utensils,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { useCart } from '../context/CartContext';
import { useToast } from '../components/common/Toast';
import { menuService } from '../services/menuService';
import { orderService, setPendingOrderId } from '../services/orderService';
import { rescueService } from '../services/rescueService';
import { slotService } from '../services/slotService';
import { formatPaise } from '../utils/currency';
import {
  formatCountdown,
  formatLocalTime,
  getHoldExpiry,
  getRemainingMs,
} from '../utils/dateTime';
import { StatusBadge } from '../components/common/StatusBadge';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';

const TERMINAL_STATES = new Set(['COLLECTED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED']);

export function DashboardPage() {
  const { user, role } = useAuth();
  const { addItem, totalCount, totalPaise, openDrawer } = useCart();
  const { showToast } = useToast();

  const isStaff = role === 'STAFF';
  const lane = isStaff ? 'STAFF' : 'STUDENT';

  const [menu, setMenu] = useState([]);
  const [orders, setOrders] = useState([]);
  const [rescueOffers, setRescueOffers] = useState([]);
  const [slots, setSlots] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [, setTick] = useState(0);

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [menuRes, ordersRes, rescueRes, slotsRes] = await Promise.allSettled([
        menuService.getMenu(),
        orderService.getOrders(),
        rescueService.getOffers(),
        slotService.getSlots(lane),
      ]);

      const fulfilledCount = [menuRes, ordersRes, rescueRes, slotsRes].filter(
        (r) => r.status === 'fulfilled'
      ).length;

      if (fulfilledCount === 0) {
        setError(menuRes.reason || ordersRes.reason || slotsRes.reason);
      }

      setMenu(menuRes.status === 'fulfilled' && Array.isArray(menuRes.value) ? menuRes.value : []);
      setOrders(
        ordersRes.status === 'fulfilled' && Array.isArray(ordersRes.value) ? ordersRes.value : []
      );
      setRescueOffers(
        rescueRes.status === 'fulfilled' && Array.isArray(rescueRes.value) ? rescueRes.value : []
      );
      setSlots(
        slotsRes.status === 'fulfilled' && Array.isArray(slotsRes.value) ? slotsRes.value : []
      );
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, [lane]);

  useEffect(() => {
    loadDashboard();
  }, [loadDashboard]);

  const activeOrder = useMemo(
    () => orders.find((o) => !TERMINAL_STATES.has(o.status)) || null,
    [orders]
  );

  const activeOrderHoldExpiry = useMemo(
    () => (activeOrder?.status === 'SLOT_HELD' ? getHoldExpiry(activeOrder) : null),
    [activeOrder]
  );

  useEffect(() => {
    if (!activeOrderHoldExpiry) return undefined;
    const interval = setInterval(() => setTick((t) => t + 1), 1000);
    return () => clearInterval(interval);
  }, [activeOrderHoldExpiry]);

  const highlights = useMemo(
    () => menu.filter((m) => m.is_available && m.stock_available > 0).slice(0, 3),
    [menu]
  );

  const categories = useMemo(
    () => Array.from(new Set(menu.map((m) => m.category).filter(Boolean))),
    [menu]
  );

  const nextAvailableSlot = useMemo(
    () => slots.find((s) => Number(s.remaining || 0) > 0) || null,
    [slots]
  );

  const handleQuickAdd = (item) => {
    addItem(item, 1);
    showToast({
      type: 'success',
      title: 'Added to draft cart',
      message: `${item.name} (${formatPaise(item.price_paise)})`,
      duration: 2000,
    });
  };

  return (
    <div className="space-y-6">
      {/* Greeting Hero */}
      <section className="rounded-3xl bg-gradient-to-r from-violet-600 via-indigo-600 to-sky-600 p-6 text-white shadow-soft sm:p-8">
        <div className="flex flex-col gap-5 md:flex-row md:items-center md:justify-between">
          <div>
            <span className="inline-flex items-center gap-1.5 rounded-full bg-white/15 px-3 py-1 text-xs font-bold uppercase tracking-wider text-white backdrop-blur-sm">
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
              {isStaff ? 'Staff Priority Service Lane' : 'Student Smart Pre-Order Hub'}
            </span>
            <h1 className="mt-3 text-2xl font-extrabold tracking-tight sm:text-3xl">
              Welcome back, {user?.name || (isStaff ? 'Staff Member' : 'Student')}
            </h1>
            <p className="mt-1.5 max-w-2xl text-sm text-indigo-100">
              {isStaff
                ? 'Book directly into the dedicated Staff priority lane (/slots?lane=STAFF) and pick up without waiting in general queues.'
                : 'Pre-order meals, reserve a capacity-verified pickup slot, and plan around your class timetable.'}
            </p>
          </div>

          <div className="flex flex-wrap gap-2.5">
            <Link
              to="/menu"
              className="inline-flex min-h-[44px] items-center gap-2 rounded-xl bg-white px-4 py-2.5 text-sm font-bold text-indigo-700 shadow-sm transition-colors hover:bg-indigo-50"
            >
              <Utensils className="h-4 w-4" aria-hidden="true" />
              Browse Menu
            </Link>
            <Link
              to="/planner"
              className="inline-flex min-h-[44px] items-center gap-2 rounded-xl border border-white/25 bg-white/10 px-4 py-2.5 text-sm font-semibold text-white backdrop-blur-sm transition-colors hover:bg-white/20"
            >
              <CalendarClock className="h-4 w-4" aria-hidden="true" />
              Campus Planner
            </Link>
            {totalCount > 0 ? (
              <button
                type="button"
                onClick={openDrawer}
                className="inline-flex min-h-[44px] items-center gap-2 rounded-xl bg-orange-500 px-4 py-2.5 text-sm font-bold text-white shadow-sm hover:bg-orange-600"
              >
                <ShoppingBag className="h-4 w-4" aria-hidden="true" />
                Cart ({totalCount}) · {formatPaise(totalPaise)}
              </button>
            ) : null}
          </div>
        </div>
      </section>

      {loading ? <SkeletonLoader variant="cards" count={3} label="Loading dashboard..." /> : null}
      {!loading && error ? (
        <ErrorMessage
          error={error}
          title="Cannot reach the SmartCanteen server"
          onRetry={loadDashboard}
        />
      ) : null}

      {!loading && !error ? (
        <>
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            {/* Active Order Card */}
            <article className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
              <div className="flex items-center justify-between">
                <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                  <ClipboardList className="h-4 w-4 text-violet-600" aria-hidden="true" />
                  Current Order Status
                </h2>
                {activeOrder ? <StatusBadge status={activeOrder.status} /> : null}
              </div>

              {activeOrder ? (
                <div className="mt-3 space-y-2">
                  <div className="flex items-baseline justify-between">
                    <p className="text-2xl font-black text-indigo-950">
                      {activeOrder.token?.token_no || activeOrder.id}
                    </p>
                    <p className="text-sm font-extrabold text-violet-700">
                      {formatPaise(activeOrder.total_paise)}
                    </p>
                  </div>
                  <p className="text-xs text-slate-600">
                    {(activeOrder.items || [])
                      .map((i) => `${i.name || i.item_id} × ${i.qty}`)
                      .join(', ')}
                  </p>
                  {activeOrder.slot?.starts_at ? (
                    <p className="text-xs font-semibold text-sky-700">
                      Pickup: {formatLocalTime(activeOrder.slot.starts_at)} –{' '}
                      {formatLocalTime(activeOrder.slot.ends_at)}
                    </p>
                  ) : null}
                  {activeOrder.status === 'SLOT_HELD' && activeOrderHoldExpiry ? (
                    <p className="text-xs font-semibold text-amber-800">
                      Hold countdown:{' '}
                      <span className="font-mono font-bold">
                        {getRemainingMs(activeOrderHoldExpiry) > 0
                          ? formatCountdown(getRemainingMs(activeOrderHoldExpiry))
                          : 'Expired'}
                      </span>
                    </p>
                  ) : null}
                  <div className="mt-2 flex flex-wrap items-center gap-3">
                    <Link
                      to={`/orders/${activeOrder.id}`}
                      className="inline-flex items-center gap-1 text-sm font-bold text-violet-700 hover:text-indigo-800"
                    >
                      Track Order &amp; QR
                      <ArrowRight className="h-4 w-4" aria-hidden="true" />
                    </Link>
                    {activeOrder.status === 'PLACED' || activeOrder.status === 'SLOT_HELD' ? (
                      <Link
                        to={`/checkout?order_id=${encodeURIComponent(activeOrder.id)}`}
                        onClick={() => setPendingOrderId(activeOrder.id)}
                        className="inline-flex items-center gap-1 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 px-3 py-1 text-xs font-bold text-white"
                      >
                        Continue checkout
                      </Link>
                    ) : null}
                  </div>
                </div>
              ) : (
                <div className="mt-3">
                  <p className="text-sm font-bold text-slate-800">No active orders</p>
                  <p className="mt-1 text-xs text-slate-500">
                    Select dishes from the menu and book a verified pickup slot.
                  </p>
                  <Link
                    to="/menu"
                    className="mt-3 inline-flex items-center gap-1 text-xs font-bold text-violet-700 hover:underline"
                  >
                    Start an order
                  </Link>
                </div>
              )}
            </article>

            {/* Queue Snapshot */}
            <article className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
              <div className="flex items-center justify-between">
                <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-500">
                  <Clock className="h-4 w-4 text-sky-600" aria-hidden="true" />
                  {lane} Pickup Lane
                </h2>
                <span className="rounded-full bg-sky-50 px-2.5 py-0.5 text-xs font-bold text-sky-800">
                  {slots.length} slots
                </span>
              </div>

              {nextAvailableSlot ? (
                <div className="mt-3 space-y-2">
                  <p className="text-lg font-extrabold text-slate-900">
                    {formatLocalTime(nextAvailableSlot.starts_at)} –{' '}
                    {formatLocalTime(nextAvailableSlot.ends_at)}
                  </p>
                  <p className="text-xs font-semibold text-emerald-700">
                    Next open slot · {nextAvailableSlot.remaining} of {nextAvailableSlot.capacity}{' '}
                    remaining
                  </p>
                  <div className="flex flex-wrap gap-3 pt-1">
                    <Link
                      to="/checkout"
                      className="inline-flex items-center gap-1 text-sm font-bold text-violet-700 hover:underline"
                    >
                      Go to Checkout
                      <ArrowRight className="h-4 w-4" aria-hidden="true" />
                    </Link>
                    <Link
                      to="/planner"
                      className="inline-flex items-center gap-1 text-sm font-semibold text-slate-600 hover:text-slate-900"
                    >
                      Plan by Deadline
                    </Link>
                  </div>
                </div>
              ) : (
                <p className="mt-3 text-sm text-slate-500">
                  No open pickup slots returned by server.
                </p>
              )}
            </article>

            {/* Food Rescue Banner */}
            <article className="rounded-2xl border border-indigo-200 bg-gradient-to-br from-indigo-50 to-sky-50 p-5 shadow-soft">
              <div className="flex items-center justify-between">
                <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-indigo-800">
                  <Leaf className="h-4 w-4 text-emerald-600" aria-hidden="true" />
                  Food Rescue Offers
                </h2>
                <span className="rounded-full bg-white px-2.5 py-0.5 text-xs font-bold text-indigo-700 shadow-sm">
                  {rescueOffers.length} live
                </span>
              </div>

              {rescueOffers.length > 0 ? (
                <div className="mt-3 space-y-2">
                  <p className="text-sm font-bold text-slate-900">
                    {rescueOffers[0].item_name}
                  </p>
                  <p className="text-lg font-black text-violet-700">
                    {formatPaise(rescueOffers[0].price_paise)}
                  </p>
                  <p className="text-xs text-slate-600">
                    Expires at {formatLocalTime(rescueOffers[0].expires_at)}
                  </p>
                  <Link
                    to="/rescue"
                    className="inline-flex items-center gap-1 text-sm font-bold text-indigo-700 hover:text-indigo-900"
                  >
                    Claim Surplus Offer
                    <ArrowRight className="h-4 w-4" aria-hidden="true" />
                  </Link>
                </div>
              ) : (
                <p className="mt-3 text-sm text-slate-600">
                  No active surplus rescue offers right now.
                </p>
              )}
            </article>
          </div>

          {/* Quick Categories */}
          {categories.length > 0 ? (
            <section
              aria-labelledby="categories-heading"
              className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft"
            >
              <div className="flex items-center justify-between">
                <h2 id="categories-heading" className="text-base font-bold text-slate-900">
                  Quick Food Categories
                </h2>
                <button
                  type="button"
                  onClick={loadDashboard}
                  className="inline-flex items-center gap-1 text-xs font-semibold text-slate-600 hover:text-violet-700"
                >
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                  Sync
                </button>
              </div>
              <div className="mt-3 flex flex-wrap gap-2">
                {categories.map((cat) => (
                  <Link
                    key={cat}
                    to={`/menu?category=${encodeURIComponent(cat)}`}
                    className="rounded-xl border border-slate-200 bg-canteen-bg px-3.5 py-2 text-xs font-bold text-slate-700 transition-colors hover:border-violet-400 hover:bg-violet-50 hover:text-violet-800"
                  >
                    {cat}
                  </Link>
                ))}
              </div>
            </section>
          ) : null}

          {/* Menu Highlights */}
          {highlights.length > 0 ? (
            <section aria-labelledby="highlights-heading" className="space-y-3">
              <div className="flex items-center justify-between">
                <h2 id="highlights-heading" className="text-lg font-bold text-slate-900">
                  Available Now — Menu Highlights
                </h2>
                <Link to="/menu" className="text-sm font-bold text-violet-700 hover:underline">
                  See all items
                </Link>
              </div>
              <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                {highlights.map((item) => (
                  <article
                    key={item.id}
                    className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-4 shadow-soft transition-transform hover:-translate-y-0.5"
                  >
                    <div>
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <span className="text-[11px] font-bold uppercase tracking-wider text-violet-600">
                            {item.category}
                          </span>
                          <h3 className="text-base font-bold text-slate-900">{item.name}</h3>
                        </div>
                        <span className="text-base font-extrabold text-indigo-700">
                          {formatPaise(item.price_paise)}
                        </span>
                      </div>
                      <p className="mt-1 text-xs text-slate-500">
                        Stock: {item.stock_available}{' '}
                        {item.cook_to_order ? '· Cook-to-order' : ''}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleQuickAdd(item)}
                      className="mt-4 inline-flex min-h-[40px] items-center justify-center gap-1.5 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-3 py-2 text-xs font-bold text-white transition-opacity hover:opacity-95"
                    >
                      <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                      Quick Add
                    </button>
                  </article>
                ))}
              </div>
            </section>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
