import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, ClipboardList, RefreshCw } from 'lucide-react';
import { orderService, setPendingOrderId } from '../services/orderService';
import { formatPaise } from '../utils/currency';
import {
  formatCountdown,
  formatLocalDateTime,
  formatLocalTime,
  getHoldExpiry,
  getRemainingMs,
} from '../utils/dateTime';
import { StatusBadge } from '../components/common/StatusBadge';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { EmptyState } from '../components/common/EmptyState';

export function OrdersListPage() {
  const [orders, setOrders] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [, setTick] = useState(0);

  const loadOrders = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await orderService.getOrders();
      setOrders(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadOrders();
  }, [loadOrders]);

  useEffect(() => {
    const hasActiveHold = orders.some(
      (o) => o.status === 'SLOT_HELD' && getHoldExpiry(o)
    );
    if (!hasActiveHold) return undefined;
    const interval = setInterval(() => setTick((t) => t + 1), 1000);
    return () => clearInterval(interval);
  }, [orders]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">My Orders</h1>
          <p className="mt-1 text-sm text-slate-600">
            Track live kitchen status, pickup tokens, and QR passes.
          </p>
        </div>
        <button
          type="button"
          onClick={loadOrders}
          disabled={loading}
          className="inline-flex min-h-[42px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          Refresh
        </button>
      </div>

      {loading ? <SkeletonLoader variant="cards" count={3} label="Loading your orders..." /> : null}
      {!loading && error ? (
        <ErrorMessage error={error} title="Unable to load orders" onRetry={loadOrders} />
      ) : null}

      {!loading && !error && orders.length === 0 ? (
        <EmptyState
          icon={ClipboardList}
          title="No orders yet"
          description="Place your first pre-order from the canteen menu."
          action={
            <Link
              to="/menu"
              className="rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-2.5 text-sm font-bold text-white"
            >
              Go to Menu
            </Link>
          }
        />
      ) : null}

      {!loading && !error && orders.length > 0 ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {orders.map((order) => (
            <article
              key={order.id}
              className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-5 shadow-soft"
            >
              <div>
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <p className="font-mono text-xs text-slate-500">{order.id}</p>
                    <p className="mt-0.5 text-lg font-extrabold text-violet-700">
                      {formatPaise(order.total_paise)}
                    </p>
                  </div>
                  <StatusBadge status={order.status} />
                </div>

                <ul className="mt-3 space-y-1 text-sm text-slate-700">
                  {(order.items || []).map((item, idx) => (
                    <li key={`${item.item_id}_${idx}`}>
                      {item.name || item.item_id} × {item.qty}
                    </li>
                  ))}
                </ul>

                <div className="mt-3 flex flex-wrap gap-3 text-xs text-slate-500">
                  {order.token?.token_no ? (
                    <span className="font-bold text-indigo-700">
                      Token: {order.token.token_no}
                    </span>
                  ) : null}
                  {order.slot?.starts_at ? (
                    <span>
                      Slot: {formatLocalTime(order.slot.starts_at)} –{' '}
                      {formatLocalTime(order.slot.ends_at)}
                    </span>
                  ) : null}
                  {order.created_at ? (
                    <span>Placed: {formatLocalDateTime(order.created_at)}</span>
                  ) : null}
                  {order.status === 'SLOT_HELD' && getHoldExpiry(order) ? (
                    <span className="font-mono font-bold text-amber-800">
                      Hold:{' '}
                      {getRemainingMs(getHoldExpiry(order)) > 0
                        ? formatCountdown(getRemainingMs(getHoldExpiry(order)))
                        : 'Expired'}
                    </span>
                  ) : null}
                </div>
              </div>

              <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-3">
                <Link
                  to={`/orders/${order.id}`}
                  className="inline-flex items-center gap-1.5 text-sm font-bold text-violet-700 hover:text-indigo-800"
                >
                  Open Live Tracker
                  <ArrowRight className="h-4 w-4" aria-hidden="true" />
                </Link>
                {order.status === 'PLACED' || order.status === 'SLOT_HELD' ? (
                  <Link
                    to={`/checkout?order_id=${encodeURIComponent(order.id)}`}
                    onClick={() => setPendingOrderId(order.id)}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-3 py-1.5 text-xs font-bold text-white shadow-sm hover:opacity-95"
                  >
                    Continue checkout
                    <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                  </Link>
                ) : null}
              </div>
            </article>
          ))}
        </div>
      ) : null}
    </div>
  );
}
