import { Check, AlertOctagon } from 'lucide-react';
import { formatLocalDateTime } from '../../utils/dateTime';

const STANDARD_STEPS = [
  { key: 'PLACED', label: 'Order Placed' },
  { key: 'SLOT_HELD', label: 'Slot Held (Awaiting Payment)' },
  { key: 'CONFIRMED', label: 'Confirmed & Sent to Kitchen' },
  { key: 'PREPARING', label: 'Preparing' },
  { key: 'READY', label: 'Ready at Counter' },
  { key: 'COLLECTED', label: 'Collected' },
];

const EXCEPTION_STATES = new Set(['CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED']);

export function OrderTimeline({ status, statusHistory = [] }) {
  const historyMap = new Map(statusHistory.map((h) => [h.status, h.at]));
  const currentIdx = STANDARD_STEPS.findIndex((step) => step.key === status);
  const isException = EXCEPTION_STATES.has(status);

  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft">
      <h2 className="text-base font-bold text-slate-900">Order Lifecycle</h2>
      {isException ? (
        <div
          role="status"
          className="mt-3 flex items-center gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-sm font-semibold text-rose-900"
        >
          <AlertOctagon className="h-4 w-4 shrink-0 text-rose-600" aria-hidden="true" />
          <span>Current backend status: {status}</span>
        </div>
      ) : null}

      <ol className="relative mt-5 space-y-4 before:absolute before:left-3 before:top-2 before:bottom-2 before:w-0.5 before:bg-slate-200">
        {STANDARD_STEPS.map((step, index) => {
          const timestamp = historyMap.get(step.key);
          const isCompleted = !isException && currentIdx >= index;
          const isCurrent = !isException && currentIdx === index;

          return (
            <li key={step.key} className="relative flex items-start gap-3.5 pl-0">
              <div
                className={`relative z-10 flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs font-bold ${
                  isCurrent
                    ? 'border-violet-600 bg-violet-600 text-white ring-4 ring-violet-100'
                    : isCompleted
                    ? 'border-indigo-600 bg-indigo-600 text-white'
                    : 'border-slate-300 bg-white text-slate-400'
                }`}
                aria-hidden="true"
              >
                {isCompleted ? <Check className="h-3.5 w-3.5" /> : index + 1}
              </div>
              <div className="min-w-0 flex-1 pt-0.5">
                <p
                  className={`text-sm font-semibold ${
                    isCurrent
                      ? 'text-violet-800'
                      : isCompleted
                      ? 'text-slate-900'
                      : 'text-slate-400'
                  }`}
                >
                  {step.label}
                  {isCurrent ? ' · Current' : ''}
                </p>
                {timestamp ? (
                  <p className="text-xs text-slate-500">{formatLocalDateTime(timestamp)}</p>
                ) : null}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
