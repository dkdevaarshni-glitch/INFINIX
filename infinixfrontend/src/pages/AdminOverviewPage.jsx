import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity,
  ArrowRight,
  BarChart3,
  ChefHat,
  FileText,
  Leaf,
  RefreshCw,
  Settings,
  ShieldCheck,
} from 'lucide-react';
import { workloadService } from '../services/workloadService';
import { rescueService } from '../services/rescueService';
import { API_BASE_URL } from '../services/apiClient';
import { ThreeServiceQueues, WorkloadSplitCards } from '../components/smart/QueueCards';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';

export function AdminOverviewPage() {
  const [snapshot, setSnapshot] = useState(null);
  const [rescueCount, setRescueCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const loadOverview = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [snap, rescueRes] = await Promise.all([
        workloadService.getOperationalSnapshot({ includeKitchen: true, includeConfig: true }),
        rescueService.getOffers().catch(() => []),
      ]);
      setSnapshot(snap);
      setRescueCount(Array.isArray(rescueRes) ? rescueRes.length : 0);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadOverview();
  }, [loadOverview]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-violet-200 bg-violet-50 px-3 py-1 text-xs font-bold uppercase tracking-wider text-violet-800">
            <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
            Admin Control Center
          </span>
          <h1 className="mt-2 text-2xl font-extrabold tracking-tight text-slate-900">
            Campus Operations Overview
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Live status across service queues, kitchen preparation, counter capacity, and backend API connectivity.
          </p>
        </div>
        <button
          type="button"
          onClick={loadOverview}
          disabled={loading}
          className="inline-flex min-h-[42px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          Refresh Overview
        </button>
      </div>

      {/* System & API Status Strip */}
      <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-soft">
        <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
          <div className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-violet-600" aria-hidden="true" />
            <span className="font-bold text-slate-900">Backend API Endpoint:</span>
            <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 font-mono font-semibold text-indigo-800">
              {API_BASE_URL}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-0.5 font-semibold text-emerald-900">
              Active Rescue Offers: {rescueCount}
            </span>
            <span className="rounded-full border border-amber-200 bg-amber-50 px-2.5 py-0.5 font-semibold text-amber-900">
              BITA Logs API: Not Exposed Yet
            </span>
          </div>
        </div>
      </section>

      {loading ? <SkeletonLoader variant="cards" count={3} label="Loading overview..." /> : null}
      {!loading && error ? (
        <ErrorMessage
          error={error}
          title="Cannot reach the SmartCanteen server"
          onRetry={loadOverview}
        />
      ) : null}

      {!loading && !error && snapshot ? (
        <>
          <ThreeServiceQueues queues={snapshot.queues} />
          <WorkloadSplitCards
            counterCapacity={snapshot.counter_capacity}
            kitchenWorkload={snapshot.kitchen_workload}
          />
        </>
      ) : null}

      {/* Quick Control Links */}
      <section className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
        {[
          {
            to: '/admin/config',
            title: 'Configuration',
            desc: 'Edit slot minutes, counters, handover & offline %',
            icon: Settings,
          },
          {
            to: '/admin/analytics',
            title: 'Impact Analytics',
            desc: 'Inspect SIMULATED wait, queue & waste charts',
            icon: BarChart3,
          },
          {
            to: '/kitchen',
            title: 'Kitchen Board',
            desc: 'Monitor live kitchen preparation columns',
            icon: ChefHat,
          },
          {
            to: '/rescue',
            title: 'Food Rescue',
            desc: `${rescueCount} active surplus offer(s) available`,
            icon: Leaf,
          },
          {
            to: '/admin/bita-logs',
            title: 'BITA Logs',
            desc: 'Check BITA audit log endpoint availability',
            icon: FileText,
          },
        ].map((card) => (
          <Link
            key={card.to}
            to={card.to}
            className="group flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-4 shadow-soft transition-colors hover:border-violet-400"
          >
            <div>
              <card.icon className="h-5 w-5 text-violet-600" aria-hidden="true" />
              <h3 className="mt-2.5 text-sm font-bold text-slate-900">{card.title}</h3>
              <p className="mt-1 text-xs text-slate-600">{card.desc}</p>
            </div>
            <span className="mt-3 inline-flex items-center gap-1 text-xs font-bold text-violet-700 group-hover:underline">
              Open
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </span>
          </Link>
        ))}
      </section>
    </div>
  );
}
