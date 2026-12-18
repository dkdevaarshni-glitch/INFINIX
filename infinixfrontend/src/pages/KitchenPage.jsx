import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, ArrowRight, ChefHat, Clock, Loader2, RefreshCw } from 'lucide-react';
import { kitchenService } from '../services/kitchenService';
import { formatLocalTime } from '../utils/dateTime';
import { normalizeKitchenBoard } from '../utils/kitchenBoard';
import { useToast } from '../components/common/Toast';
import { StatusBadge } from '../components/common/StatusBadge';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';

const COLUMNS = [
  {
    key: 'placed_or_confirmed',
    title: 'CONFIRMED',
    subtitle: 'Ready to start cooking',
    nextStatus: 'PREPARING',
    actionLabel: 'Start Preparing',
    btnClass: 'bg-gradient-to-r from-violet-600 to-indigo-600 hover:opacity-95 text-white',
    badgeClass: 'bg-indigo-600 text-white',
  },
  {
    key: 'preparing',
    title: 'PREPARING',
    subtitle: 'In active kitchen prep',
    nextStatus: 'READY',
    actionLabel: 'Mark Ready',
    btnClass: 'bg-sky-600 hover:bg-sky-700 text-white',
    badgeClass: 'bg-violet-600 text-white',
  },
  {
    key: 'ready',
    title: 'READY',
    subtitle: 'Waiting at pickup counter',
    nextStatus: 'COLLECTED',
    actionLabel: 'Mark Collected',
    btnClass: 'bg-emerald-600 hover:bg-emerald-700 text-white',
    badgeClass: 'bg-emerald-600 text-white',
  },
];

export function KitchenPage() {
  const [board, setBoard] = useState(() => normalizeKitchenBoard(null));
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [updatingOrderId, setUpdatingOrderId] = useState(null);

  const { showToast } = useToast();

  const fetchBoard = useCallback(async (showSpinner = false) => {
    if (showSpinner) setLoading(true);
    try {
      const data = await kitchenService.getBoard();
      setBoard(normalizeKitchenBoard(data));
      setError(null);
    } catch (err) {
      setError(err);
    } finally {
      if (showSpinner) setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchBoard(true);
    const interval = setInterval(() => {
      fetchBoard(false);
    }, 3000);
    return () => clearInterval(interval);
  }, [fetchBoard]);

  const handleTransition = async (orderId, toStatus) => {
    if (updatingOrderId) return;
    setActionError(null);
    setUpdatingOrderId(orderId);
    try {
      await kitchenService.updateOrderStatus(orderId, toStatus);
      showToast({
        type: 'success',
        title: `Order updated to ${toStatus}`,
        message: `Order ${orderId}`,
        duration: 2200,
      });
      await fetchBoard(false);
    } catch (err) {
      setActionError(err);
    } finally {
      setUpdatingOrderId(null);
    }
  };

  const totalActive =
    board.placed_or_confirmed.length + board.preparing.length + board.ready.length;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <ChefHat className="h-6 w-6 text-violet-600" aria-hidden="true" />
            <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
              Kitchen Operations Board
            </h1>
          </div>
          <p className="mt-1 text-xs text-slate-600">
            Auto-refreshing every 3 seconds · One-tap backend-enforced status updates
          </p>
        </div>
        <button
          type="button"
          onClick={() => fetchBoard(true)}
          className="inline-flex min-h-[44px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-4 py-2 text-sm font-semibold text-slate-800 shadow-sm hover:bg-slate-50"
        >
          <RefreshCw className="h-4 w-4" aria-hidden="true" />
          Sync Now
        </button>
      </div>

      {/* Operational Count Strip */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-soft">
          <p className="text-xs font-semibold text-slate-500">Confirmed Queue</p>
          <p className="mt-1 text-2xl font-black text-indigo-700">
            {board.placed_or_confirmed.length}
          </p>
        </div>
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-soft">
          <p className="text-xs font-semibold text-slate-500">Preparing</p>
          <p className="mt-1 text-2xl font-black text-violet-700">{board.preparing.length}</p>
        </div>
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-soft">
          <p className="text-xs font-semibold text-slate-500">Ready at Counter</p>
          <p className="mt-1 text-2xl font-black text-emerald-600">{board.ready.length}</p>
        </div>
        <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-soft">
          <p className="text-xs font-semibold text-slate-500">Total Active</p>
          <p className="mt-1 text-2xl font-black text-slate-900">{totalActive}</p>
        </div>
      </div>

      {actionError ? (
        <ErrorMessage error={actionError} title="Status transition failed" />
      ) : null}

      {!loading && !error && board.unrecognized ? (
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
                  {board.received_keys.length > 0 ? board.received_keys.join(', ') : '(none)'}
                </span>
              </p>
            </div>
          </div>
        </div>
      ) : null}

      {loading ? <SkeletonLoader variant="cards" count={3} label="Loading kitchen board..." /> : null}

      {!loading && error ? (
        <ErrorMessage
          error={error}
          title="Cannot reach the SmartCanteen kitchen API"
          onRetry={() => fetchBoard(true)}
        />
      ) : null}

      {!loading && !error ? (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
          {COLUMNS.map((col) => {
            const orders = board[col.key] || [];
            return (
              <section
                key={col.key}
                aria-labelledby={`col-heading-${col.key}`}
                className="flex flex-col rounded-2xl border border-slate-200 bg-white shadow-soft"
              >
                <div className="flex items-center justify-between rounded-t-2xl border-b border-slate-200 bg-slate-50/90 px-4 py-3.5">
                  <div>
                    <h2 id={`col-heading-${col.key}`} className="text-base font-extrabold text-slate-900">
                      {col.title}
                    </h2>
                    <p className="text-xs text-slate-500">{col.subtitle}</p>
                  </div>
                  <span
                    className={`inline-flex h-7 min-w-[28px] items-center justify-center rounded-full px-2.5 text-xs font-bold ${col.badgeClass}`}
                  >
                    {orders.length}
                  </span>
                </div>

                <div className="flex-1 space-y-3 p-4">
                  {orders.length === 0 ? (
                    <p className="py-8 text-center text-sm text-slate-400">
                      No orders in {col.title}
                    </p>
                  ) : (
                    orders.map((order) => {
                      const isBusy = updatingOrderId === order.id;
                      return (
                        <article
                          key={order.id}
                          className="rounded-2xl border border-slate-200 bg-canteen-bg p-4"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <div>
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-xl font-black text-indigo-950">
                                  {order.token?.token_no || 'No Token'}
                                </span>
                                {order.lane ? (
                                  <span className="rounded-md bg-indigo-100 px-2 py-0.5 text-[11px] font-bold text-indigo-900">
                                    {order.lane}
                                  </span>
                                ) : null}
                                {order.priority ? (
                                  <span className="rounded-md bg-amber-100 px-2 py-0.5 text-[11px] font-bold text-amber-900">
                                    Priority: {order.priority}
                                  </span>
                                ) : null}
                              </div>
                              <p className="font-mono text-xs text-slate-500">{order.id}</p>
                            </div>
                            <StatusBadge status={order.status} />
                          </div>

                          <ul className="mt-3 space-y-1 border-t border-slate-200 pt-2.5 text-sm font-bold text-slate-900">
                            {(order.items || []).map((item, idx) => (
                              <li key={`${item.item_id}_${idx}`} className="flex justify-between">
                                <span>{item.name || item.item_id}</span>
                                <span className="font-extrabold text-violet-700">× {item.qty}</span>
                              </li>
                            ))}
                          </ul>

                          <div className="mt-3 flex flex-wrap items-center gap-3 text-xs text-slate-600">
                            {order.slot?.starts_at ? (
                              <span className="inline-flex items-center gap-1 font-medium">
                                <Clock className="h-3.5 w-3.5 text-violet-600" aria-hidden="true" />
                                Pickup: {formatLocalTime(order.slot.starts_at)} –{' '}
                                {formatLocalTime(order.slot.ends_at)}
                              </span>
                            ) : null}
                          </div>

                          <button
                            type="button"
                            disabled={Boolean(updatingOrderId)}
                            onClick={() => handleTransition(order.id, col.nextStatus)}
                            className={`mt-4 flex min-h-[52px] w-full items-center justify-center gap-2 rounded-xl px-4 py-3 text-base font-bold shadow-sm transition-all disabled:cursor-not-allowed disabled:opacity-50 ${col.btnClass}`}
                          >
                            {isBusy ? (
                              <>
                                <Loader2 className="h-5 w-5 animate-spin" aria-hidden="true" />
                                Updating...
                              </>
                            ) : (
                              <>
                                {col.actionLabel}
                                <ArrowRight className="h-5 w-5" aria-hidden="true" />
                              </>
                            )}
                          </button>
                        </article>
                      );
                    })
                  )}
                </div>
              </section>
            );
          })}
        </div>
      ) : null}

      {board.stations && board.stations.length > 0 ? (
        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
          <h2 className="text-base font-bold text-slate-900">Station Workload (Server-Reported)</h2>
          <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
            {board.stations.map((station) => (
              <div key={station.id || station.name} className="rounded-xl border border-slate-200 bg-canteen-bg p-3">
                <p className="text-sm font-bold text-slate-900">{station.name}</p>
                <p className="mt-1 text-xs text-slate-600">
                  Load: {station.load ?? '—'} / {station.capacity ?? '—'}
                </p>
              </div>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
