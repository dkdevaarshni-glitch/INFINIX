import { ChefHat, Clock, Footprints, Users } from 'lucide-react';

export function ThreeServiceQueues({ queues }) {
  if (!queues) return null;

  const { student, staff, offline } = queues;

  return (
    <section aria-labelledby="queues-heading" className="space-y-3">
      <div>
        <h2 id="queues-heading" className="text-lg font-bold text-slate-900">
          Three Service Queues (Shared Kitchen Resources)
        </h2>
        <p className="text-xs text-slate-600">
          Student pre-orders, Staff priority pre-orders, and Offline walk-in orders use separate counter lanes while sharing kitchen preparation capacity.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        {/* 1. Student Queue */}
        <article className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
          <div className="flex items-center justify-between">
            <span className="rounded-full border border-violet-200 bg-violet-50 px-2.5 py-0.5 text-xs font-bold text-violet-800">
              Queue 1 · STUDENT
            </span>
            <Users className="h-4 w-4 text-violet-600" aria-hidden="true" />
          </div>
          <h3 className="mt-3 text-base font-bold text-slate-900">Student Pre-Orders</h3>
          {student?.error ? (
            <p className="mt-2 text-xs text-rose-700">{student.error.message}</p>
          ) : (
            <div className="mt-3 space-y-1 text-sm">
              <p className="flex justify-between">
                <span className="text-slate-600">Booked across slots:</span>
                <span className="font-bold text-slate-900">{student?.booked ?? 0}</span>
              </p>
              <p className="flex justify-between">
                <span className="text-slate-600">Remaining capacity:</span>
                <span className="font-bold text-violet-700">
                  {student?.remaining ?? 0} / {student?.capacity ?? 0}
                </span>
              </p>
              <p className="text-xs text-slate-500">
                Active slots returned: {student?.slotCount ?? 0}
              </p>
            </div>
          )}
        </article>

        {/* 2. Staff Queue */}
        <article className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
          <div className="flex items-center justify-between">
            <span className="rounded-full border border-sky-200 bg-sky-50 px-2.5 py-0.5 text-xs font-bold text-sky-800">
              Queue 2 · STAFF
            </span>
            <Clock className="h-4 w-4 text-sky-600" aria-hidden="true" />
          </div>
          <h3 className="mt-3 text-base font-bold text-slate-900">Staff Priority Pre-Orders</h3>
          {staff?.error ? (
            <p className="mt-2 text-xs text-rose-700">{staff.error.message}</p>
          ) : (
            <div className="mt-3 space-y-1 text-sm">
              <p className="flex justify-between">
                <span className="text-slate-600">Booked across slots:</span>
                <span className="font-bold text-slate-900">{staff?.booked ?? 0}</span>
              </p>
              <p className="flex justify-between">
                <span className="text-slate-600">Remaining capacity:</span>
                <span className="font-bold text-sky-700">
                  {staff?.remaining ?? 0} / {staff?.capacity ?? 0}
                </span>
              </p>
              <p className="text-xs text-slate-500">
                Active slots returned: {staff?.slotCount ?? 0}
              </p>
            </div>
          )}
        </article>

        {/* 3. Offline Walk-in Queue */}
        <article className="rounded-2xl border border-dashed border-slate-300 bg-white/70 p-5 shadow-soft">
          <div className="flex items-center justify-between">
            <span className="rounded-full bg-slate-200 px-2.5 py-0.5 text-xs font-bold text-slate-800">
              Queue 3 · OFFLINE
            </span>
            <Footprints className="h-4 w-4 text-slate-600" aria-hidden="true" />
          </div>
          <h3 className="mt-3 text-base font-bold text-slate-900">Normal Walk-In Counter</h3>
          <div className="mt-3 space-y-1.5 text-sm">
            <p className="flex justify-between">
              <span className="text-slate-600">Configured reserve (`offline_pct`):</span>
              <span className="font-bold text-slate-900">
                {offline?.configured_pct !== null && offline?.configured_pct !== undefined
                  ? `${offline.configured_pct}%`
                  : 'Not provided by current API'}
              </span>
            </p>
            <p className="text-xs text-slate-600">{offline?.note}</p>
          </div>
        </article>
      </div>
    </section>
  );
}

export function WorkloadSplitCards({ counterCapacity, kitchenWorkload }) {
  return (
    <section aria-labelledby="workload-heading" className="space-y-3">
      <div>
        <h2 id="workload-heading" className="text-lg font-bold text-slate-900">
          Kitchen Preparation vs. Pickup-Counter Workload
        </h2>
        <p className="text-xs text-slate-600">
          Kept visually separate: a pickup slot passes only when both kitchen preparation workload and pickup-counter handover workload pass on the backend.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {/* Kitchen Preparation Workload */}
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-base font-bold text-slate-900">
              <ChefHat className="h-5 w-5 text-violet-600" aria-hidden="true" />
              Kitchen Preparation Workload
            </h3>
            <span className="rounded-full bg-violet-50 px-2.5 py-0.5 text-xs font-semibold text-violet-800">
              Shared Kitchen
            </span>
          </div>

          {kitchenWorkload?.available ? (
            <div className="mt-4 space-y-3">
              {kitchenWorkload.unrecognized ? (
                <div className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950">
                  <p className="font-bold">Kitchen board response format not recognized</p>
                  <p className="mt-0.5 font-mono">
                    Keys: {(kitchenWorkload.received_keys || []).join(', ') || '(none)'}
                  </p>
                </div>
              ) : null}
              <div className="grid grid-cols-3 gap-2 text-center">
                <div className="rounded-xl bg-canteen-bg p-3">
                  <p className="text-xs text-slate-500">Confirmed</p>
                  <p className="text-xl font-black text-indigo-700">
                    {kitchenWorkload.counts.confirmed}
                  </p>
                </div>
                <div className="rounded-xl bg-violet-50 p-3">
                  <p className="text-xs text-violet-800">Preparing</p>
                  <p className="text-xl font-black text-violet-700">
                    {kitchenWorkload.counts.preparing}
                  </p>
                </div>
                <div className="rounded-xl bg-emerald-50 p-3">
                  <p className="text-xs text-emerald-800">Ready</p>
                  <p className="text-xl font-black text-emerald-700">
                    {kitchenWorkload.counts.ready}
                  </p>
                </div>
              </div>

              {kitchenWorkload.prep_capacity_supported ? (
                <div className="rounded-xl border border-violet-200 bg-violet-50 p-3 text-xs text-violet-950">
                  Server prep load: {kitchenWorkload.prep_load ?? '—'} /{' '}
                  {kitchenWorkload.prep_capacity ?? '—'}
                </div>
              ) : (
                <p className="rounded-xl border border-dashed border-slate-300 bg-slate-50 p-3 text-xs text-slate-600">
                  Not provided by current API: station-level kitchen prep capacity is omitted from `/kitchen/board` (showing live order counts only).
                </p>
              )}

              {kitchenWorkload.stations && kitchenWorkload.stations.length > 0 ? (
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  {kitchenWorkload.stations.map((st) => (
                    <div
                      key={st.id || st.name}
                      className="rounded-xl border border-slate-200 p-2.5 text-xs"
                    >
                      <p className="font-bold text-slate-900">{st.name}</p>
                      <p className="text-slate-600">
                        Load: {st.load ?? '—'} / {st.capacity ?? '—'}
                      </p>
                    </div>
                  ))}
                </div>
              ) : null}
            </div>
          ) : (
            <p className="mt-4 rounded-xl border border-dashed border-slate-300 bg-slate-50 p-4 text-xs text-slate-600">
              {kitchenWorkload?.error?.message ||
                'Kitchen board workload data is only accessible to KITCHEN and ADMIN roles.'}
            </p>
          )}
        </div>

        {/* Pickup-Counter Workload */}
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
          <div className="flex items-center justify-between">
            <h3 className="flex items-center gap-2 text-base font-bold text-slate-900">
              <Clock className="h-5 w-5 text-sky-600" aria-hidden="true" />
              Pickup-Counter Handover Capacity
            </h3>
            <span className="rounded-full bg-sky-50 px-2.5 py-0.5 text-xs font-semibold text-sky-800">
              Server Slots
            </span>
          </div>

          <div className="mt-4 space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="rounded-xl bg-canteen-bg p-3">
                <p className="text-xs text-slate-500">Booked / Pre-Order Cap</p>
                <p className="mt-1 text-xl font-black text-indigo-900">
                  {counterCapacity?.combined_slot_booked ?? 0} /{' '}
                  {counterCapacity?.combined_slot_capacity ?? 0}
                </p>
              </div>
              <div className="rounded-xl bg-canteen-bg p-3">
                <p className="text-xs text-slate-500">Theoretical Counter / Slot</p>
                <p className="mt-1 text-xl font-black text-violet-700">
                  {counterCapacity?.theoretical_per_slot ?? '—'}
                </p>
              </div>
            </div>

            {counterCapacity?.config ? (
              <p className="text-xs text-slate-600">
                Active config: {counterCapacity.config.counters} counters ·{' '}
                {counterCapacity.config.slot_minutes} min slots ·{' '}
                {counterCapacity.config.handover_min} min handover. Actual slot acceptance is enforced by the backend.
              </p>
            ) : (
              <p className="text-xs text-slate-500">
                Admin configuration values are not provided for this session or unavailable from `/admin/config`.
              </p>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
