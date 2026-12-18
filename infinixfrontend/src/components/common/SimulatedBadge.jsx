import { FlaskConical } from 'lucide-react';

export function SimulatedBadge({ label = 'SIMULATED' }) {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-sky-300 bg-sky-50 px-3 py-1 text-xs font-bold uppercase tracking-wider text-sky-900">
      <FlaskConical className="h-3.5 w-3.5 text-sky-600" aria-hidden="true" />
      {label}
    </span>
  );
}
