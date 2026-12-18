import { Check, ShieldQuestion, X } from 'lucide-react';

export function ConfirmAction({ action, busy = false, onConfirm, onCancel }) {
  if (!action) return null;

  return (
    <div className="mt-2 rounded-xl border border-indigo-200 bg-indigo-50 p-3 text-slate-900">
      <div className="flex items-start gap-2">
        <ShieldQuestion className="mt-0.5 h-4 w-4 shrink-0 text-indigo-700" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="text-xs font-bold uppercase tracking-wider text-indigo-900">
            Confirmation Required ({action.tool})
          </p>
          <p className="mt-1 text-sm font-medium text-slate-900">{action.summary}</p>
        </div>
      </div>

      <div className="mt-3 flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => onConfirm(action.id)}
          className="inline-flex flex-1 items-center justify-center gap-1 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 px-3 py-2 text-xs font-bold text-white hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Check className="h-3.5 w-3.5" aria-hidden="true" />
          Confirm
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onCancel(action.id)}
          className="inline-flex flex-1 items-center justify-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
          Cancel
        </button>
      </div>
    </div>
  );
}
