import { ShieldAlert } from 'lucide-react';

export function MockBadge({ label = 'MOCK PAYMENT' }) {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-300 bg-amber-50 px-3 py-1 text-xs font-bold uppercase tracking-wider text-amber-900">
      <ShieldAlert className="h-3.5 w-3.5 text-amber-600" aria-hidden="true" />
      {label}
    </span>
  );
}
