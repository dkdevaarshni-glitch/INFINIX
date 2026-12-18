const STATUS_MAP = {
  PLACED: {
    label: 'PLACED',
    classes: 'bg-sky-50 text-sky-800 border-sky-200',
  },
  SLOT_HELD: {
    label: 'SLOT_HELD (Unpaid)',
    classes: 'bg-amber-50 text-amber-800 border-amber-200',
  },
  CONFIRMED: {
    label: 'CONFIRMED',
    classes: 'bg-indigo-50 text-indigo-800 border-indigo-200',
  },
  PREPARING: {
    label: 'PREPARING',
    classes: 'bg-violet-50 text-violet-800 border-violet-200',
  },
  READY: {
    label: 'READY FOR PICKUP',
    classes: 'bg-emerald-100 text-emerald-900 border-emerald-300',
  },
  COLLECTED: {
    label: 'COLLECTED',
    classes: 'bg-emerald-600 text-white border-emerald-600',
  },
  CANCELLED: {
    label: 'CANCELLED',
    classes: 'bg-rose-50 text-rose-800 border-rose-200',
  },
  NO_SHOW_FLAGGED: {
    label: 'NO_SHOW_FLAGGED',
    classes: 'bg-rose-100 text-rose-900 border-rose-300',
  },
  WASTED: {
    label: 'WASTED',
    classes: 'bg-rose-100 text-rose-900 border-rose-300',
  },
};

export function StatusBadge({ status }) {
  const entry = STATUS_MAP[status] || {
    label: status || 'UNKNOWN',
    classes: 'bg-slate-100 text-slate-700 border-slate-200',
  };

  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-bold tracking-wide ${entry.classes}`}
    >
      {entry.label}
    </span>
  );
}
