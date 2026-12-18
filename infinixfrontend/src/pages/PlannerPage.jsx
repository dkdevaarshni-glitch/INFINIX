import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertCircle,
  ArrowRight,
  CalendarClock,
  Clock,
  Footprints,
  Info,
  RefreshCw,
  ShieldCheck,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { bitaService } from '../services/bitaService';
import { formatLocalTime } from '../utils/dateTime';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';

export function PlannerPage() {
  const { role } = useAuth();
  const lane = role === 'STAFF' ? 'STAFF' : 'STUDENT';

  const [deadlineTime, setDeadlineTime] = useState('13:00');
  const [breakStart, setBreakStart] = useState('12:30');
  const [breakEnd, setBreakEnd] = useState('13:00');
  const [context, setContext] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const loadPlanner = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await bitaService.getPlannerContext({ lane, deadlineTime });
      setContext(res);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, [lane, deadlineTime]);

  useEffect(() => {
    loadPlanner();
  }, [loadPlanner]);

  const handleCheck = (e) => {
    e.preventDefault();
    loadPlanner();
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-violet-200 bg-violet-50 px-3 py-1 text-xs font-bold uppercase tracking-wider text-violet-800">
            <CalendarClock className="h-3.5 w-3.5" aria-hidden="true" />
            BITA &amp; Campus-Time Planner
          </span>
          <h1 className="mt-2 text-2xl font-extrabold tracking-tight text-slate-900">
            Class-Deadline Booking &amp; Break Planner
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Coordinate when to leave class, collect your meal, eat, and return before your next lecture.
          </p>
        </div>
        <button
          type="button"
          onClick={loadPlanner}
          disabled={loading}
          className="inline-flex min-h-[42px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          Refresh Server Slots
        </button>
      </div>

      {/* Deadline & Break Form */}
      <form
        onSubmit={handleCheck}
        className="grid grid-cols-1 gap-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-soft sm:grid-cols-4 sm:items-end"
      >
        <div>
          <label htmlFor="break-start" className="block text-xs font-bold text-slate-700">
            Break Starts
          </label>
          <input
            id="break-start"
            type="time"
            value={breakStart}
            onChange={(e) => setBreakStart(e.target.value)}
            className="mt-1.5 min-h-[44px] w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-violet-600 focus:outline-none"
          />
        </div>
        <div>
          <label htmlFor="break-end" className="block text-xs font-bold text-slate-700">
            Break Ends
          </label>
          <input
            id="break-end"
            type="time"
            value={breakEnd}
            onChange={(e) => setBreakEnd(e.target.value)}
            className="mt-1.5 min-h-[44px] w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-violet-600 focus:outline-none"
          />
        </div>
        <div>
          <label htmlFor="class-deadline" className="block text-xs font-bold text-slate-700">
            Must Return to Class By
          </label>
          <input
            id="class-deadline"
            type="time"
            value={deadlineTime}
            onChange={(e) => setDeadlineTime(e.target.value)}
            className="mt-1.5 min-h-[44px] w-full rounded-xl border border-slate-300 px-3 py-2 text-sm focus:border-violet-600 focus:outline-none"
          />
        </div>
        <button
          type="submit"
          className="min-h-[44px] rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-2.5 text-sm font-bold text-white shadow-sm hover:opacity-95"
        >
          Check BITA Availability
        </button>
      </form>

      {loading ? <SkeletonLoader variant="cards" count={3} label="Checking BITA and slots..." /> : null}
      {!loading && error ? (
        <ErrorMessage error={error} title="Unable to load planner data" onRetry={loadPlanner} />
      ) : null}

      {!loading && !error && context ? (
        <>
          {!context.bita_supported ? (
            <div
              role="status"
              className="rounded-2xl border border-amber-300 bg-amber-50 p-5 text-amber-950 shadow-sm"
            >
              <div className="flex items-start gap-3">
                <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-amber-700" aria-hidden="true" />
                <div className="space-y-2">
                  <h2 className="text-sm font-extrabold uppercase tracking-wider">
                    Live BITA &amp; Timetable Recommendations Unavailable
                  </h2>
                  <p className="text-sm">{context.unavailable_reason}</p>
                  <p className="text-xs text-amber-900">
                    To preserve single-source-of-truth integrity, the frontend never computes walking-time feasibility or BITA urgency scores client-side. Authoritative server pickup slots from <code className="rounded bg-amber-100 px-1">/slots?lane={lane}</code> are shown below.
                  </p>
                  <div className="pt-1">
                    <p className="text-xs font-bold text-amber-950">
                      Required Backend Integration Endpoints:
                    </p>
                    <ul className="mt-1 list-disc pl-5 text-xs text-amber-900">
                      {context.required_backend_capabilities.map((cap) => (
                        <li key={cap}>{cap}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              </div>
            </div>
          ) : null}

          <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-bold text-slate-900">
                Campus-Time Timeline Structure (Target Deadline: {deadlineTime})
              </h2>
              <span className="rounded-full bg-violet-50 px-2.5 py-0.5 text-xs font-semibold text-violet-800">
                Break: {breakStart} – {breakEnd}
              </span>
            </div>

            <ol className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-4">
              {[
                {
                  step: '1. Leave Class',
                  icon: Footprints,
                  value: context.timetable_supported ? 'Backend provided' : 'Awaiting timetable API',
                },
                {
                  step: '2. Collect Order',
                  icon: Clock,
                  value: context.server_slots[0]
                    ? `Next slot ${formatLocalTime(context.server_slots[0].starts_at)}`
                    : 'No open slots',
                },
                {
                  step: '3. Eat & Buffer',
                  icon: Info,
                  value: context.bita_supported ? 'Backend buffer' : 'Awaiting BITA API',
                },
                {
                  step: '4. Return by Deadline',
                  icon: ShieldCheck,
                  value: `Target ${deadlineTime}`,
                },
              ].map((node) => (
                <li
                  key={node.step}
                  className="rounded-xl border border-slate-200 bg-canteen-bg p-4"
                >
                  <div className="flex items-center gap-2 text-xs font-bold text-violet-700">
                    <node.icon className="h-4 w-4" aria-hidden="true" />
                    <span>{node.step}</span>
                  </div>
                  <p className="mt-2 text-sm font-semibold text-slate-800">{node.value}</p>
                </li>
              ))}
            </ol>
          </section>

          <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-bold text-slate-900">
                  Authoritative Pickup Slots ({lane} Queue)
                </h2>
                <p className="text-xs text-slate-500">
                  Capacity and availability come directly from the backend `/slots` endpoint.
                </p>
              </div>
              <Link
                to="/checkout"
                className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-2 text-xs font-bold text-white shadow-sm hover:opacity-95"
              >
                Book a Slot in Checkout
                <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
              </Link>
            </div>

            {context.server_slots.length === 0 ? (
              <p className="mt-4 text-sm text-slate-500">
                No slots were returned by the server for the {lane} lane.
              </p>
            ) : (
              <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {context.server_slots.map((slot) => {
                  const isFull = Number(slot.remaining || 0) <= 0;
                  return (
                    <div
                      key={slot.id}
                      className={`rounded-xl border p-4 ${
                        isFull
                          ? 'border-slate-200 bg-slate-100 opacity-75'
                          : 'border-slate-200 bg-canteen-bg'
                      }`}
                    >
                      <p className="text-sm font-bold text-slate-900">
                        {formatLocalTime(slot.starts_at)} – {formatLocalTime(slot.ends_at)}
                      </p>
                      <p className="mt-1 text-xs font-semibold text-violet-700">
                        {isFull
                          ? 'Full (0 remaining)'
                          : `${slot.remaining} remaining of ${slot.capacity}`}
                      </p>
                      <p className="mt-2 text-[11px] text-slate-500">
                        BITA feasibility:{' '}
                        {slot.bita_feasibility || 'Unavailable until BITA endpoint is connected'}
                      </p>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </>
      ) : null}
    </div>
  );
}
