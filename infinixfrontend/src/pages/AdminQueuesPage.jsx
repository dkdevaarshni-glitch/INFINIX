import { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { workloadService } from '../services/workloadService';
import { formatLocalTime } from '../utils/dateTime';
import { ThreeServiceQueues, WorkloadSplitCards } from '../components/smart/QueueCards';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';

export function AdminQueuesPage() {
  const [snapshot, setSnapshot] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const loadSnapshot = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const snap = await workloadService.getOperationalSnapshot({
        includeKitchen: true,
        includeConfig: true,
      });
      setSnapshot(snap);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadSnapshot();
  }, [loadSnapshot]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
            Service Queues &amp; Workload Monitor
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Monitor Student, Staff, and Offline queue allocations alongside kitchen and counter capacities.
          </p>
        </div>
        <button
          type="button"
          onClick={loadSnapshot}
          disabled={loading}
          className="inline-flex min-h-[42px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          Refresh
        </button>
      </div>

      {loading ? <SkeletonLoader variant="cards" count={3} label="Loading queues..." /> : null}
      {!loading && error ? (
        <ErrorMessage
          error={error}
          title="Cannot reach the SmartCanteen server"
          onRetry={loadSnapshot}
        />
      ) : null}

      {!loading && !error && snapshot ? (
        <>
          <ThreeServiceQueues queues={snapshot.queues} />
          <WorkloadSplitCards
            counterCapacity={snapshot.counter_capacity}
            kitchenWorkload={snapshot.kitchen_workload}
          />

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            {[
              { title: 'Student Queue Slots', slots: snapshot.queues.student.slots },
              { title: 'Staff Queue Slots', slots: snapshot.queues.staff.slots },
            ].map((group) => (
              <section
                key={group.title}
                className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft"
              >
                <h2 className="text-base font-bold text-slate-900">{group.title}</h2>
                {(group.slots || []).length === 0 ? (
                  <p className="mt-3 text-xs text-slate-500">
                    No slot data returned by server.
                  </p>
                ) : (
                  <div className="mt-3 overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-200 text-slate-500">
                        <tr>
                          <th scope="col" className="py-2 pr-3">Window</th>
                          <th scope="col" className="py-2 pr-3">Booked</th>
                          <th scope="col" className="py-2 pr-3">Remaining</th>
                          <th scope="col" className="py-2">Capacity</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {group.slots.map((slot) => (
                          <tr key={slot.id}>
                            <td className="py-2 pr-3 font-semibold text-slate-800">
                              {formatLocalTime(slot.starts_at)} – {formatLocalTime(slot.ends_at)}
                            </td>
                            <td className="py-2 pr-3">{slot.booked}</td>
                            <td className="py-2 pr-3 font-bold text-violet-700">{slot.remaining}</td>
                            <td className="py-2">{slot.capacity}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            ))}
          </div>
        </>
      ) : null}
    </div>
  );
}
