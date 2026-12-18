export function SkeletonLoader({ variant = 'cards', count = 3, label = 'Loading content...' }) {
  if (variant === 'table') {
    return (
      <div
        role="status"
        aria-label={label}
        className="space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-soft"
      >
        <div className="h-5 w-48 animate-pulse rounded-lg bg-slate-200" />
        <div className="space-y-2.5 pt-2">
          {Array.from({ length: count }).map((_, idx) => (
            <div key={idx} className="h-10 w-full animate-pulse rounded-xl bg-slate-100" />
          ))}
        </div>
        <span className="visually-hidden">{label}</span>
      </div>
    );
  }

  if (variant === 'detail') {
    return (
      <div role="status" aria-label={label} className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="space-y-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-soft lg:col-span-2">
          <div className="h-6 w-52 animate-pulse rounded-lg bg-slate-200" />
          <div className="h-24 w-full animate-pulse rounded-xl bg-slate-100" />
          <div className="h-32 w-full animate-pulse rounded-xl bg-slate-100" />
        </div>
        <div className="h-64 animate-pulse rounded-2xl border border-slate-200 bg-white p-6 shadow-soft" />
        <span className="visually-hidden">{label}</span>
      </div>
    );
  }

  return (
    <div
      role="status"
      aria-label={label}
      className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3"
    >
      {Array.from({ length: count }).map((_, idx) => (
        <div
          key={idx}
          className="rounded-2xl border border-slate-200 bg-white p-5 shadow-soft"
        >
          <div className="h-28 w-full animate-pulse rounded-xl bg-violet-100/70" />
          <div className="mt-4 h-5 w-2/3 animate-pulse rounded-lg bg-slate-200" />
          <div className="mt-2 h-4 w-1/2 animate-pulse rounded-lg bg-slate-100" />
          <div className="mt-4 h-10 w-full animate-pulse rounded-xl bg-slate-200" />
        </div>
      ))}
      <span className="visually-hidden">{label}</span>
    </div>
  );
}
