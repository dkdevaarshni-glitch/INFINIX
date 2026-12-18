import { Inbox } from 'lucide-react';

export function EmptyState({ icon: Icon = Inbox, title, description, action = null }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-slate-300 bg-white/90 px-6 py-10 text-center shadow-soft">
      <div className="mb-3 rounded-2xl bg-violet-50 p-3.5 text-violet-600">
        <Icon className="h-6 w-6" aria-hidden="true" />
      </div>
      <h3 className="text-base font-bold text-slate-900">{title}</h3>
      {description ? <p className="mt-1 max-w-md text-sm text-slate-600">{description}</p> : null}
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}
