import { AlertTriangle, RefreshCw } from 'lucide-react';

export function ErrorMessage({ error, title = 'Something went wrong', onRetry = null }) {
  if (!error) return null;
  const message = typeof error === 'string' ? error : error.message || 'Unexpected error.';
  const code = typeof error === 'object' ? error.code : null;
  const requestId = typeof error === 'object' ? error.request_id : null;

  return (
    <div
      className="rounded-2xl border border-rose-200 bg-rose-50 p-4 text-rose-950 shadow-sm"
      role="alert"
    >
      <div className="flex items-start gap-3">
        <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-600" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-bold">{title}</h3>
            {code ? (
              <span className="rounded-md bg-rose-100 px-2 py-0.5 font-mono text-xs font-semibold text-rose-800">
                {code}
              </span>
            ) : null}
          </div>
          <p className="mt-1 text-sm text-rose-800">{message}</p>
          {requestId ? (
            <p className="mt-1 font-mono text-xs text-rose-600">Request ID: {requestId}</p>
          ) : null}
          {onRetry ? (
            <button
              type="button"
              onClick={onRetry}
              className="mt-3 inline-flex items-center gap-1.5 rounded-xl bg-rose-600 px-3.5 py-1.5 text-xs font-bold text-white transition-colors hover:bg-rose-700"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              Retry
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
