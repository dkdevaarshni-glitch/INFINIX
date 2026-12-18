import { AlertCircle, Clock, Sparkles } from 'lucide-react';
import { formatLocalTime } from '../../utils/dateTime';

export function SlotCard({
  slot,
  isSelected = false,
  isAlternative = false,
  disabled = false,
  onSelect,
}) {
  const remaining = Number(slot.remaining ?? 0);
  const capacity = Number(slot.capacity ?? 0);
  const booked = Number(slot.booked ?? Math.max(0, capacity - remaining));
  const isFull = remaining <= 0;
  const utilizationPct = capacity > 0 ? Math.min(100, Math.round((booked / capacity) * 100)) : 100;

  return (
    <button
      type="button"
      disabled={isFull || disabled}
      onClick={() => onSelect(slot)}
      aria-pressed={isSelected}
      className={`w-full rounded-2xl border p-4 text-left transition-all ${
        isFull
          ? 'cursor-not-allowed border-slate-200 bg-slate-100 opacity-70'
          : isSelected
          ? 'border-violet-600 bg-violet-50 ring-2 ring-violet-500/20 shadow-sm'
          : isAlternative
          ? 'border-orange-300 bg-orange-50/70 hover:border-orange-500'
          : 'border-slate-200 bg-white hover:border-violet-400 hover:shadow-sm'
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-sm font-bold text-slate-900">
          <Clock className="h-4 w-4 text-violet-600" aria-hidden="true" />
          <span>
            {formatLocalTime(slot.starts_at)} – {formatLocalTime(slot.ends_at)}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {isAlternative ? (
            <span className="inline-flex items-center gap-1 rounded-full bg-orange-100 px-2.5 py-0.5 text-[11px] font-bold text-orange-900">
              <Sparkles className="h-3 w-3" aria-hidden="true" />
              Alternative
            </span>
          ) : null}
          {slot.is_exceptional_final ? (
            <span className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-50 px-2.5 py-0.5 text-[11px] font-semibold text-amber-900">
              <AlertCircle className="h-3 w-3" aria-hidden="true" />
              Final slot
            </span>
          ) : null}
        </div>
      </div>

      <div className="mt-3 flex items-center justify-between text-xs">
        <span className={`font-bold ${isFull ? 'text-rose-700' : 'text-violet-700'}`}>
          {isFull ? 'No remaining capacity' : `${remaining} remaining of ${capacity}`}
        </span>
        <span className="text-slate-500">Booked: {booked}</span>
      </div>

      <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-200" aria-hidden="true">
        <div
          className={`h-full rounded-full transition-all ${
            isFull ? 'bg-rose-500' : utilizationPct >= 80 ? 'bg-amber-500' : 'bg-gradient-to-r from-violet-600 to-sky-500'
          }`}
          style={{ width: `${utilizationPct}%` }}
        />
      </div>
    </button>
  );
}
