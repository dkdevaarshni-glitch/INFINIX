import { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertTriangle, ClipboardList, RefreshCw } from 'lucide-react';
import { orderService } from '../services/orderService';
import { formatPaise } from '../utils/currency';
import { formatLocalDateTime, formatLocalTime } from '../utils/dateTime';
import { normalizeKitchenBoard } from '../utils/kitchenBoard';
import { StatusBadge } from '../components/common/StatusBadge';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { EmptyState } from '../components/common/EmptyState';

export function KitchenOrdersPage() {
  const [orders, setOrders] = useState([]);
  const [unrecognizedKeys, setUnrecognizedKeys] = useState(null);
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const loadOrders = useCallback(async () => {
    setLoading(true);
    setError(null);
    setUnrecognizedKeys(null);
    try {
      const data = await orderService.getOrders();
      if (Array.isArray(data)) {
        setOrders(data);
      } else {
        const normalized = normalizeKitchenBoard(data);
        if (normalized.unrecognized) {
          setOrders([]);
          setUnrecognizedKeys(normalized.received_keys);
        } else {
          setOrders(normalized.all_orders);
        }
      }
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadOrders();
  }, [loadOrders]);

  const filtered = useMemo(() => {
    if (statusFilter === 'ALL') return orders;
    return orders.filter((o) => o.status === statusFilter);
  }, [orders, statusFilter]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
            All Canteen Orders
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Inspect active, collected, and flagged orders across queues.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Filter orders by status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="min-h-[42px] rounded-xl border border-slate-300 bg-white px-3 text-xs font-semibold text-slate-800"
          >
            <option value="ALL">All Statuses</option>
            <option value="CONFIRMED">CONFIRMED</option>
            <option value="PREPARING">PREPARING</option>
            <option value="READY">READY</option>
            <option value="COLLECTED">COLLECTED</option>
            <option value="NO_SHOW_FLAGGED">NO_SHOW_FLAGGED</option>
          </select>
          <button
            type="button"
            onClick={loadOrders}
            className="inline-flex min-h-[42px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {unrecognizedKeys !== null ? (
        <div
          role="alert"
          className="rounded-2xl border border-amber-300 bg-amber-50 p-4 text-amber-950 shadow-sm"
        >
          <div className="flex items-start gap-3">
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-700" aria-hidden="true" />
            <div>
              <p className="text-sm font-bold">Kitchen board response format not recognized</p>
              <p className="mt-1 text-xs">
                Top-level keys received:{' '}
                <span className="font-mono font-semibold">
                  {unrecognizedKeys.length > 0 ? unrecognizedKeys.join(', ') : '(none)'}
                </span>
              </p>
            </div>
          </div>
        </div>
      ) : null}

      {loading ? <SkeletonLoader variant="table" count={5} label="Loading orders..." /> : null}
      {!loading && error ? (
        <ErrorMessage error={error} title="Unable to load orders" onRetry={loadOrders} />
      ) : null}

      {!loading && !error && filtered.length === 0 ? (
        <EmptyState
          icon={ClipboardList}
          title="No orders match this filter"
          description="Try switching the status filter or refreshing."
        />
      ) : null}

      {!loading && !error && filtered.length > 0 ? (
        <div className="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-soft">
          <table className="w-full text-left text-sm">
            <caption className="visually-hidden">Canteen order list</caption>
            <thead className="border-b border-slate-200 bg-slate-50 text-xs font-bold uppercase tracking-wider text-slate-600">
              <tr>
                <th scope="col" className="px-4 py-3">Order / Token</th>
                <th scope="col" className="px-4 py-3">Lane</th>
                <th scope="col" className="px-4 py-3">Items</th>
                <th scope="col" className="px-4 py-3">Pickup Slot</th>
                <th scope="col" className="px-4 py-3">Total</th>
                <th scope="col" className="px-4 py-3">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {filtered.map((order) => (
                <tr key={order.id} className="hover:bg-canteen-bg">
                  <td className="px-4 py-3">
                    <p className="font-bold text-indigo-950">
                      {order.token?.token_no || '—'}
                    </p>
                    <p className="font-mono text-xs text-slate-500">{order.id}</p>
                  </td>
                  <td className="px-4 py-3 text-xs font-bold text-slate-700">
                    {order.lane || '—'}
                  </td>
                  <td className="px-4 py-3 text-xs text-slate-700">
                    {(order.items || [])
                      .map((i) => `${i.name || i.item_id} × ${i.qty}`)
                      .join(', ')}
                  </td>
                  <td className="px-4 py-3 text-xs text-slate-600">
                    {order.slot?.starts_at
                      ? `${formatLocalTime(order.slot.starts_at)} – ${formatLocalTime(order.slot.ends_at)}`
                      : formatLocalDateTime(order.created_at)}
                  </td>
                  <td className="px-4 py-3 font-bold text-violet-700">
                    {formatPaise(order.total_paise)}
                  </td>
                  <td className="px-4 py-3">
                    <StatusBadge status={order.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}
