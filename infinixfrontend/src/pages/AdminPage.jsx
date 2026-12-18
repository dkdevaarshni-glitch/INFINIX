import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  BarChart,
  Bar,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { BarChart3, CheckCircle2, FileText, Loader2, Save, Settings } from 'lucide-react';
import { adminService } from '../services/adminService';
import { useToast } from '../components/common/Toast';
import { SimulatedBadge } from '../components/common/SimulatedBadge';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { EmptyState } from '../components/common/EmptyState';

const TABS = [
  { id: 'config', label: 'Configuration', icon: Settings },
  { id: 'analytics', label: 'Impact Analytics', icon: BarChart3 },
  { id: 'bita', label: 'BITA Logs', icon: FileText },
];

export function AdminPage({ initialTab = 'config' }) {
  const [activeTab, setActiveTab] = useState(initialTab);
  const { showToast } = useToast();

  useEffect(() => {
    setActiveTab(initialTab);
  }, [initialTab]);

  // Config state
  const [config, setConfig] = useState({
    slot_minutes: '',
    counters: '',
    handover_min: '',
    offline_pct: '',
  });
  const [configLoading, setConfigLoading] = useState(true);
  const [configError, setConfigError] = useState(null);
  const [savingConfig, setSavingConfig] = useState(false);
  const [configValidationError, setConfigValidationError] = useState('');
  const [configSavedBanner, setConfigSavedBanner] = useState(false);

  // Analytics state
  const [analytics, setAnalytics] = useState(null);
  const [analyticsLoading, setAnalyticsLoading] = useState(true);
  const [analyticsError, setAnalyticsError] = useState(null);

  const loadConfig = useCallback(async () => {
    setConfigLoading(true);
    setConfigError(null);
    try {
      const data = await adminService.getConfig();
      setConfig({
        slot_minutes: data.slot_minutes ?? '',
        counters: data.counters ?? '',
        handover_min: data.handover_min ?? '',
        offline_pct: data.offline_pct ?? '',
      });
    } catch (err) {
      setConfigError(err);
    } finally {
      setConfigLoading(false);
    }
  }, []);

  const loadAnalytics = useCallback(async () => {
    setAnalyticsLoading(true);
    setAnalyticsError(null);
    try {
      const data = await adminService.getAnalyticsSummary();
      setAnalytics(data);
    } catch (err) {
      setAnalyticsError(err);
    } finally {
      setAnalyticsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadConfig();
    loadAnalytics();
  }, [loadConfig, loadAnalytics]);

  const capacityPreview = useMemo(() => {
    const slotMinutes = Number(config.slot_minutes);
    const counters = Number(config.counters);
    const handoverMin = Number(config.handover_min);
    if (
      !Number.isFinite(slotMinutes) ||
      !Number.isFinite(counters) ||
      !Number.isFinite(handoverMin) ||
      slotMinutes <= 0 ||
      counters <= 0 ||
      handoverMin <= 0
    ) {
      return null;
    }
    return counters * Math.floor(slotMinutes / handoverMin);
  }, [config]);

  const handleSaveConfig = async (e) => {
    e.preventDefault();
    if (savingConfig) return;
    setConfigValidationError('');
    setConfigSavedBanner(false);

    const payload = {
      slot_minutes: Number(config.slot_minutes),
      counters: Number(config.counters),
      handover_min: Number(config.handover_min),
      offline_pct: Number(config.offline_pct),
    };

    if (
      !Number.isFinite(payload.slot_minutes) ||
      payload.slot_minutes < 1 ||
      !Number.isFinite(payload.counters) ||
      payload.counters < 1 ||
      !Number.isFinite(payload.handover_min) ||
      payload.handover_min < 1 ||
      !Number.isFinite(payload.offline_pct) ||
      payload.offline_pct < 0 ||
      payload.offline_pct > 100
    ) {
      setConfigValidationError(
        'Enter positive values for slot_minutes, counters, and handover_min, and keep offline_pct between 0 and 100.'
      );
      return;
    }

    setSavingConfig(true);
    setConfigError(null);
    try {
      const updated = await adminService.updateConfig(payload);
      setConfig({
        slot_minutes: updated.slot_minutes,
        counters: updated.counters,
        handover_min: updated.handover_min,
        offline_pct: updated.offline_pct,
      });
      setConfigSavedBanner(true);
      showToast({
        type: 'success',
        title: 'Configuration saved',
        message: 'Backend capacity rules updated.',
      });
    } catch (err) {
      setConfigError(err);
    } finally {
      setSavingConfig(false);
    }
  };

  const chartSeries = useMemo(() => {
    if (!analytics?.baseline || !analytics?.smart) return [];
    const b = analytics.baseline;
    const s = analytics.smart;
    return [
      {
        metric: 'Avg Wait (min)',
        baseline: b.avg_wait_min ?? b.wait_time_min ?? 0,
        smart: s.avg_wait_min ?? s.wait_time_min ?? 0,
      },
      {
        metric: 'Queue Length',
        baseline: b.queue_length ?? 0,
        smart: s.queue_length ?? 0,
      },
      {
        metric: 'Food Waste (%)',
        baseline: b.food_waste_pct ?? 0,
        smart: s.food_waste_pct ?? 0,
      },
    ];
  }, [analytics]);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
          Admin Operations &amp; Analytics
        </h1>
        <p className="mt-1 text-sm text-slate-600">
          Manage slot/counter parameters and inspect simulated campus impact metrics.
        </p>
      </div>

      {/* Tab Bar */}
      <div
        role="tablist"
        aria-label="Admin sections"
        className="flex flex-wrap gap-2 border-b border-slate-200 pb-3"
      >
        {TABS.map((tab) => {
          const isSelected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              id={`tab-${tab.id}`}
              aria-selected={isSelected}
              aria-controls={`panel-${tab.id}`}
              onClick={() => setActiveTab(tab.id)}
              className={`inline-flex min-h-[42px] items-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition-colors ${
                isSelected
                  ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white shadow-sm'
                  : 'border border-slate-200 bg-white text-slate-700 hover:bg-violet-50 hover:text-violet-800'
              }`}
            >
              <tab.icon className="h-4 w-4" aria-hidden="true" />
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* A. Configuration Tab */}
      {activeTab === 'config' ? (
        <section
          role="tabpanel"
          id="panel-config"
          aria-labelledby="tab-config"
          className="grid grid-cols-1 gap-6 lg:grid-cols-3"
        >
          <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-soft lg:col-span-2">
            <h2 className="text-lg font-bold text-slate-900">Slot &amp; Counter Configuration</h2>
            <p className="mt-1 text-xs text-slate-500">
              Updates are validated and persisted by the backend.
            </p>

            {configLoading ? (
              <div className="mt-4">
                <SkeletonLoader variant="table" count={4} label="Loading configuration..." />
              </div>
            ) : null}

            {!configLoading && configError ? (
              <div className="mt-4">
                <ErrorMessage error={configError} title="Configuration error" onRetry={loadConfig} />
              </div>
            ) : null}

            {!configLoading && !configError ? (
              <form onSubmit={handleSaveConfig} className="mt-5 space-y-4">
                {configValidationError ? (
                  <p role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
                    {configValidationError}
                  </p>
                ) : null}

                {configSavedBanner ? (
                  <div
                    role="status"
                    className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm font-semibold text-emerald-900"
                  >
                    <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                    Configuration saved to backend.
                  </div>
                ) : null}

                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div>
                    <label htmlFor="slot_minutes" className="block text-sm font-semibold text-slate-800">
                      Slot Duration (`slot_minutes`)
                    </label>
                    <input
                      id="slot_minutes"
                      name="slot_minutes"
                      type="number"
                      min="1"
                      required
                      value={config.slot_minutes}
                      onChange={(e) =>
                        setConfig((prev) => ({ ...prev, slot_minutes: e.target.value }))
                      }
                      className="mt-1.5 min-h-[44px] w-full rounded-xl border border-slate-300 px-3.5 py-2 text-sm focus:border-violet-600 focus:outline-none"
                    />
                  </div>

                  <div>
                    <label htmlFor="counters" className="block text-sm font-semibold text-slate-800">
                      Active Pickup Counters (`counters`)
                    </label>
                    <input
                      id="counters"
                      name="counters"
                      type="number"
                      min="1"
                      required
                      value={config.counters}
                      onChange={(e) =>
                        setConfig((prev) => ({ ...prev, counters: e.target.value }))
                      }
                      className="mt-1.5 min-h-[44px] w-full rounded-xl border border-slate-300 px-3.5 py-2 text-sm focus:border-violet-600 focus:outline-none"
                    />
                  </div>

                  <div>
                    <label htmlFor="handover_min" className="block text-sm font-semibold text-slate-800">
                      Handover Time (`handover_min`)
                    </label>
                    <input
                      id="handover_min"
                      name="handover_min"
                      type="number"
                      min="1"
                      required
                      value={config.handover_min}
                      onChange={(e) =>
                        setConfig((prev) => ({ ...prev, handover_min: e.target.value }))
                      }
                      className="mt-1.5 min-h-[44px] w-full rounded-xl border border-slate-300 px-3.5 py-2 text-sm focus:border-violet-600 focus:outline-none"
                    />
                  </div>

                  <div>
                    <label htmlFor="offline_pct" className="block text-sm font-semibold text-slate-800">
                      Offline Walk-in Allocation (`offline_pct`)
                    </label>
                    <input
                      id="offline_pct"
                      name="offline_pct"
                      type="number"
                      min="0"
                      max="100"
                      required
                      value={config.offline_pct}
                      onChange={(e) =>
                        setConfig((prev) => ({ ...prev, offline_pct: e.target.value }))
                      }
                      className="mt-1.5 min-h-[44px] w-full rounded-xl border border-slate-300 px-3.5 py-2 text-sm focus:border-violet-600 focus:outline-none"
                    />
                  </div>
                </div>

                <div className="pt-2">
                  <button
                    type="submit"
                    disabled={savingConfig}
                    className="inline-flex min-h-[46px] items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-5 py-2.5 text-sm font-bold text-white shadow-sm hover:opacity-95 disabled:opacity-60"
                  >
                    {savingConfig ? (
                      <>
                        <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                        Saving...
                      </>
                    ) : (
                      <>
                        <Save className="h-4 w-4" aria-hidden="true" />
                        Save Configuration
                      </>
                    )}
                  </button>
                </div>
              </form>
            ) : null}
          </div>

          <aside className="rounded-2xl border border-slate-200 bg-white p-6 shadow-soft">
            <span className="rounded-full bg-violet-50 px-2.5 py-0.5 text-[11px] font-bold uppercase tracking-wider text-violet-800">
              Administrative Preview
            </span>
            <h3 className="mt-2 text-base font-bold text-slate-900">
              Theoretical Counter Capacity
            </h3>
            <p className="mt-1 font-mono text-xs text-slate-500">
              counters × floor(slot_minutes / handover_min)
            </p>
            <p className="mt-4 text-4xl font-black text-violet-700">
              {capacityPreview !== null ? `${capacityPreview} orders / slot` : '—'}
            </p>
            <p className="mt-3 text-xs text-slate-600">
              Informational preview only — not a booking guarantee. Actual slot acceptance is enforced by the backend across kitchen preparation load, counter handover load, and walk-in queues.
            </p>
          </aside>
        </section>
      ) : null}

      {/* B. Impact Analytics Tab */}
      {activeTab === 'analytics' ? (
        <section
          role="tabpanel"
          id="panel-analytics"
          aria-labelledby="tab-analytics"
          className="space-y-6"
        >
          {analyticsLoading ? (
            <SkeletonLoader variant="cards" count={3} label="Loading analytics summary..." />
          ) : null}

          {!analyticsLoading && analyticsError ? (
            <ErrorMessage
              error={analyticsError}
              title="Unable to load analytics"
              onRetry={loadAnalytics}
            />
          ) : null}

          {!analyticsLoading && !analyticsError && chartSeries.length === 0 ? (
            <EmptyState
              icon={BarChart3}
              title="No analytics data available"
              description="The backend returned no baseline or smart impact metrics."
            />
          ) : null}

          {!analyticsLoading && !analyticsError && chartSeries.length > 0 ? (
            <div className="space-y-6">
              <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-soft">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-lg font-bold text-slate-900">
                      Baseline vs SmartCanteen Impact Comparison
                    </h2>
                    <p className="mt-0.5 text-xs text-slate-500">
                      Comparison of average waiting time, queue length, and food waste.
                    </p>
                  </div>
                  <SimulatedBadge label={analytics?.label || 'SIMULATED'} />
                </div>

                <div className="mt-6 h-80 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={chartSeries} margin={{ top: 10, right: 20, left: 0, bottom: 5 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
                      <XAxis dataKey="metric" />
                      <YAxis />
                      <Tooltip />
                      <Legend />
                      <Bar dataKey="baseline" name="Baseline (Walk-in)" fill="#94a3b8" radius={[6, 6, 0, 0]} />
                      <Bar dataKey="smart" name="SmartCanteen" fill="#7c3aed" radius={[6, 6, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </div>

              <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                {chartSeries.map((row) => (
                  <div
                    key={row.metric}
                    className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="text-sm font-bold text-slate-900">{row.metric}</h3>
                      <SimulatedBadge label={analytics?.label || 'SIMULATED'} />
                    </div>
                    <div className="mt-4 flex items-baseline justify-between">
                      <div>
                        <p className="text-xs text-slate-500">Baseline</p>
                        <p className="text-xl font-bold text-slate-700">{row.baseline}</p>
                      </div>
                      <div className="text-right">
                        <p className="text-xs text-violet-700">Smart</p>
                        <p className="text-2xl font-black text-violet-700">{row.smart}</p>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      {/* C. BITA Logs Tab */}
      {activeTab === 'bita' ? (
        <section
          role="tabpanel"
          id="panel-bita"
          aria-labelledby="tab-bita"
          className="rounded-2xl border border-slate-200 bg-white p-6 shadow-soft"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-lg font-bold text-slate-900">
                BITA — Break-Aware Intelligent Token Allocation Logs
              </h2>
              <p className="mt-1 text-xs text-slate-500">
                Backend audit log view for break-aware token scheduling decisions.
              </p>
            </div>
            <span className="rounded-full border border-slate-300 bg-slate-100 px-3 py-1 text-xs font-bold uppercase tracking-wider text-slate-700">
              Endpoint Not Present
            </span>
          </div>

          <div className="mt-5">
            <EmptyState
              icon={FileText}
              title="BITA log data unavailable from the current API"
              description="The currently supplied API contract does not define a BITA logs endpoint. Once the backend exposes a BITA logs route, records will appear here without client-side priority estimation."
            />
          </div>
        </section>
      ) : null}
    </div>
  );
}
