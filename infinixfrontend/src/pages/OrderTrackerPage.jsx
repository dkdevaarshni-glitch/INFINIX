import { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, ArrowRight, Clock, RefreshCw } from 'lucide-react';
import { orderService, setPendingOrderId } from '../services/orderService';
import { formatPaise } from '../utils/currency';
import { formatLocalTime } from '../utils/dateTime';
import { StatusBadge } from '../components/common/StatusBadge';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { TokenQR } from '../components/orders/TokenQR';
import { OrderTimeline } from '../components/orders/OrderTimeline';

const TERMINAL_STATES = new Set(['COLLECTED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED']);

export function OrderTrackerPage() {
  const { id } = useParams();
  const [order, setOrder] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const fetchOrder = useCallback(
    async (showLoader = false) => {
      if (showLoader) setLoading(true);
      try {
        const data = await orderService.getOrderById(id);
        setOrder(data);
        setError(null);
      } catch (err) {
        setError(err);
      } finally {
        if (showLoader) setLoading(false);
      }
    },
    [id]
  );

  useEffect(() => {
    fetchOrder(true);
  }, [fetchOrder]);

  useEffect(() => {
    if (!order || TERMINAL_STATES.has(order.status)) {
      return undefined;
    }
    const interval = setInterval(() => {
      fetchOrder(false);
    }, 5000);
    return () => clearInterval(interval);
  }, [order, fetchOrder]);

  const isTerminal = order ? TERMINAL_STATES.has(order.status) : false;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Link
            to="/orders"
            className="inline-flex min-h-[40px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            All Orders
          </Link>
          <div>
            <h1 className="text-xl font-extrabold text-slate-900 sm:text-2xl">
              Order Tracker
            </h1>
            <p className="font-mono text-xs text-slate-500">Order ID: {id}</p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {order ? <StatusBadge status={order.status} /> : null}
          <button
            type="button"
            onClick={() => fetchOrder(true)}
            className="inline-flex min-h-[40px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {loading ? <SkeletonLoader variant="detail" label="Loading order status..." /> : null}

      {!loading && error ? (
        <ErrorMessage error={error} title="Unable to load order" onRetry={() => fetchOrder(true)} />
      ) : null}

      {!loading && order ? (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-xs text-slate-600 shadow-sm">
            <span>
              {isTerminal
                ? 'Order reached terminal state. Live polling stopped.'
                : 'Live updates active — polling backend every 5 seconds.'}
            </span>
            <div className="flex items-center gap-3">
              {order.lane ? (
                <span className="font-bold text-violet-700">Lane: {order.lane}</span>
              ) : null}
              {order.status === 'PLACED' || order.status === 'SLOT_HELD' ? (
                <Link
                  to={`/checkout?order_id=${encodeURIComponent(order.id)}`}
                  onClick={() => setPendingOrderId(order.id)}
                  className="inline-flex items-center gap-1 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 px-3 py-1.5 text-xs font-bold text-white shadow-sm hover:opacity-95"
                >
                  Continue checkout
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                </Link>
              ) : null}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
            <div className="space-y-6 lg:col-span-2">
              <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
                <h2 className="text-base font-bold text-slate-900">Items &amp; Pickup Window</h2>
                <ul className="mt-3 divide-y divide-slate-100 text-sm">
                  {(order.items || []).map((item, idx) => (
                    <li key={`${item.item_id}_${idx}`} className="flex justify-between py-2.5">
                      <span className="text-slate-800">
                        {item.name || item.item_id} × {item.qty}
                      </span>
                      <span className="font-semibold text-slate-900">
                        {item.price_paise
                          ? formatPaise(item.price_paise * item.qty)
                          : 'Included'}
                      </span>
                    </li>
                  ))}
                </ul>

                <div className="mt-3 flex items-center justify-between border-t border-slate-200 pt-3">
                  <span className="text-sm font-bold text-slate-900">Total Amount</span>
                  <span className="text-lg font-extrabold text-violet-700">
                    {formatPaise(order.total_paise)}
                  </span>
                </div>

                {order.slot?.starts_at ? (
                  <div className="mt-4 flex items-center gap-2 rounded-xl bg-canteen-bg px-3.5 py-2.5 text-sm font-medium text-slate-800">
                    <Clock className="h-4 w-4 text-violet-600" aria-hidden="true" />
                    <span>
                      Pickup Slot: {formatLocalTime(order.slot.starts_at)} –{' '}
                      {formatLocalTime(order.slot.ends_at)}
                    </span>
                  </div>
                ) : null}
              </div>

              <OrderTimeline status={order.status} statusHistory={order.status_history} />
            </div>

            <div>
              <TokenQR token={order.token} status={order.status} />
            </div>
          </div>
        </>
      ) : null}
    </div>
  );
}
