import { useNavigate } from 'react-router-dom';
import { AlertTriangle, LogOut, Shield, User } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { API_BASE_URL } from '../services/apiClient';

export function ProfilePage() {
  const { user, role, logout } = useAuth();
  const navigate = useNavigate();

  const handleLogout = () => {
    logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <div>
        <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
          Profile &amp; Session
        </h1>
        <p className="mt-1 text-sm text-slate-600">
          Active JWT session details and role access summary.
        </p>
      </div>

      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-soft">
        <div className="flex items-center gap-4">
          <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-violet-600 to-indigo-600 text-white shadow-sm">
            <User className="h-7 w-7" aria-hidden="true" />
          </div>
          <div>
            <h2 className="text-lg font-bold text-slate-900">{user?.name || 'SmartCanteen User'}</h2>
            <p className="text-sm text-slate-600">{user?.email || '—'}</p>
            <span className="mt-1 inline-flex items-center gap-1 rounded-full border border-violet-200 bg-violet-50 px-2.5 py-0.5 text-xs font-bold text-violet-800">
              <Shield className="h-3 w-3" aria-hidden="true" />
              Role: {role}
            </span>
          </div>
        </div>

        <dl className="mt-6 grid grid-cols-1 gap-4 border-t border-slate-200 pt-5 text-sm sm:grid-cols-2">
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wider text-slate-500">User ID</dt>
            <dd className="mt-1 font-mono font-semibold text-slate-900">{user?.id || '—'}</dd>
          </div>
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wider text-slate-500">
              Assigned Pickup Lane
            </dt>
            <dd className="mt-1 font-semibold text-slate-900">
              {role === 'STAFF'
                ? 'STAFF (Priority Lane)'
                : role === 'STUDENT'
                ? 'STUDENT'
                : 'N/A (Operations)'}
            </dd>
          </div>
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wider text-slate-500">
              API Base URL
            </dt>
            <dd className="mt-1 font-mono text-xs font-semibold text-indigo-700">
              {API_BASE_URL}
            </dd>
          </div>
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wider text-slate-500">
              Session Storage
            </dt>
            <dd className="mt-1 text-slate-700">Memory + sessionStorage JWT</dd>
          </div>
        </dl>

        {user?.reliability_notice ? (
          <div className="mt-5 flex items-start gap-3 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950">
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-700" aria-hidden="true" />
            <div>
              <p className="font-bold">Backend Reliability Notice ({user.reliability_tier || 'FLAGGED'})</p>
              <p className="mt-0.5 text-xs">{user.reliability_notice}</p>
            </div>
          </div>
        ) : null}

        <div className="mt-6 border-t border-slate-200 pt-5">
          <button
            type="button"
            onClick={handleLogout}
            className="inline-flex min-h-[44px] items-center gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-sm font-bold text-rose-800 hover:bg-rose-100"
          >
            <LogOut className="h-4 w-4" aria-hidden="true" />
            Sign Out &amp; Clear Session
          </button>
        </div>
      </section>
    </div>
  );
}
