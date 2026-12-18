import { Loader2 } from 'lucide-react';

export function LoadingSpinner({ label = 'Loading...', size = 'md' }) {
  const iconSize = size === 'sm' ? 'h-4 w-4' : size === 'lg' ? 'h-8 w-8' : 'h-5 w-5';
  return (
    <div className="flex items-center justify-center gap-2.5 py-6 text-slate-600" role="status">
      <Loader2 className={`${iconSize} animate-spin text-violet-600`} aria-hidden="true" />
      <span className="text-sm font-medium">{label}</span>
    </div>
  );
}
