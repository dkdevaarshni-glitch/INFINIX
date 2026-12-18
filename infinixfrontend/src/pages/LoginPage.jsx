import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AlertCircle,
  CalendarClock,
  Clock,
  Eye,
  EyeOff,
  Leaf,
  Loader2,
  QrCode,
  Sparkles,
  UtensilsCrossed,
  X,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { consumeSessionExpiredFlag } from '../services/apiClient';
import { ErrorMessage } from '../components/common/ErrorMessage';

const DEMO_ACCOUNTS = [
  { label: 'Student', email: 'student01@demo.local', roleTag: 'STUDENT' },
  { label: 'Student (Low Rel.)', email: 'student07@demo.local', roleTag: 'STUDENT' },
  { label: 'Staff', email: 'staff01@demo.local', roleTag: 'STAFF' },
  { label: 'Kitchen', email: 'kitchen01@demo.local', roleTag: 'KITCHEN' },
  { label: 'Admin', email: 'admin01@demo.local', roleTag: 'ADMIN' },
];

export function LoginPage() {
  const { login, getDefaultRouteForRole } = useAuth();
  const navigate = useNavigate();

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);
  const [sessionExpired, setSessionExpired] = useState(() => consumeSessionExpiredFlag());

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (submitting) return;
    setError(null);
    setSubmitting(true);
    try {
      const response = await login({ email: email.trim(), password });
      const destination = getDefaultRouteForRole(response.role);
      navigate(destination, { replace: true });
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  };

  const handleQuickFill = (demoEmail) => {
    setEmail(demoEmail);
    setPassword('demo123');
    setError(null);
  };

  return (
    <div className="min-h-screen bg-canteen-bg px-4 py-8 sm:px-6 lg:flex lg:items-center lg:justify-center">
      <div className="mx-auto grid w-full max-w-5xl overflow-hidden rounded-3xl border border-slate-200 bg-white shadow-soft lg:grid-cols-2">
        {/* Left Branding & Gradient Panel */}
        <section className="flex flex-col justify-between bg-gradient-to-br from-violet-600 via-indigo-600 to-indigo-800 p-8 text-white sm:p-10">
          <div>
            <div className="inline-flex items-center gap-3">
              <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-white/15 backdrop-blur">
                <UtensilsCrossed className="h-6 w-6 text-white" aria-hidden="true" />
              </div>
              <div>
                <h1 className="text-2xl font-extrabold tracking-tight">SmartCanteen</h1>
                <p className="text-xs font-medium text-indigo-100">
                  Intelligent Campus Pickup System
                </p>
              </div>
            </div>

            <h2 className="mt-8 text-2xl font-extrabold leading-tight sm:text-3xl">
              Skip the break-time queue. Pick up right on schedule.
            </h2>
            <p className="mt-3 text-sm leading-relaxed text-indigo-100">
              SmartCanteen coordinates Student, Staff, and Walk-in queues with live kitchen and counter capacity validation.
            </p>
          </div>

          <div className="mt-8 grid grid-cols-2 gap-3">
            {[
              { icon: Clock, title: 'Smart Slots', desc: 'Capacity-verified windows' },
              { icon: QrCode, title: 'QR Tokens', desc: 'Fast counter handover' },
              { icon: CalendarClock, title: 'BITA Ready', desc: 'Break-aware planning' },
              { icon: Leaf, title: 'Food Rescue', desc: 'Zero-waste surplus claims' },
            ].map((feat) => (
              <div
                key={feat.title}
                className="rounded-2xl border border-white/15 bg-white/10 p-3.5 backdrop-blur-sm"
              >
                <feat.icon className="h-5 w-5 text-sky-200" aria-hidden="true" />
                <p className="mt-2 text-xs font-bold text-white">{feat.title}</p>
                <p className="text-[11px] text-indigo-100">{feat.desc}</p>
              </div>
            ))}
          </div>
        </section>

        {/* Right Sign-In Form */}
        <section className="p-6 sm:p-10">
          <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-violet-600">
            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            Campus Portal Sign-In
          </div>
          <h2 className="mt-1.5 text-xl font-extrabold text-slate-900">
            Sign in to your account
          </h2>
          <p className="mt-1 text-xs text-slate-500">
            Authenticated via FastAPI JWT across Student, Staff, Kitchen, and Admin roles.
          </p>

          {sessionExpired ? (
            <div
              role="alert"
              className="mt-4 flex items-center justify-between gap-3 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-xs font-semibold text-amber-950"
            >
              <span className="flex items-center gap-2">
                <AlertCircle className="h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
                Your session expired. Please sign in again.
              </span>
              <button
                type="button"
                onClick={() => setSessionExpired(false)}
                aria-label="Dismiss session expired notice"
                className="rounded-lg p-1 text-amber-800 hover:bg-amber-100"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
          ) : null}

          {error ? (
            <div className="mt-4">
              <ErrorMessage error={error} title="Sign-in failed" />
            </div>
          ) : null}

          <form onSubmit={handleSubmit} className="mt-5 space-y-4">
            <div>
              <label htmlFor="email" className="block text-sm font-semibold text-slate-800">
                Email address
              </label>
              <input
                id="email"
                name="email"
                type="email"
                required
                autoComplete="username"
                spellCheck="false"
                enterKeyHint="next"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="student01@demo.local"
                className="mt-1.5 min-h-[46px] w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-base text-slate-900 transition-colors focus:border-violet-600 focus:outline-none"
              />
            </div>

            <div>
              <label htmlFor="password" className="block text-sm font-semibold text-slate-800">
                Password
              </label>
              <div className="relative mt-1.5">
                <input
                  id="password"
                  name="password"
                  type={showPassword ? 'text' : 'password'}
                  required
                  autoComplete="current-password"
                  enterKeyHint="done"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Enter password"
                  className="min-h-[46px] w-full rounded-xl border border-slate-300 px-3.5 py-2.5 pr-12 text-base text-slate-900 transition-colors focus:border-violet-600 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-pressed={showPassword}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded-lg p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                >
                  {showPassword ? (
                    <EyeOff className="h-4 w-4" aria-hidden="true" />
                  ) : (
                    <Eye className="h-4 w-4" aria-hidden="true" />
                  )}
                </button>
              </div>
            </div>

            <button
              type="submit"
              disabled={submitting}
              className="flex min-h-[48px] w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-3 text-sm font-bold text-white shadow-sm transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {submitting ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  Signing in...
                </>
              ) : (
                'Sign In'
              )}
            </button>
          </form>

          <div className="mt-6 border-t border-slate-200 pt-5">
            <p className="text-xs font-bold uppercase tracking-wider text-slate-500">
              Demo Credentials Quick-Fill
            </p>
            <div className="mt-2.5 flex flex-wrap gap-2">
              {DEMO_ACCOUNTS.map((acc) => (
                <button
                  key={acc.email}
                  type="button"
                  onClick={() => handleQuickFill(acc.email)}
                  className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-canteen-bg px-3 py-1.5 text-xs font-semibold text-slate-700 transition-colors hover:border-violet-400 hover:bg-violet-50 hover:text-violet-800"
                >
                  <span className="font-bold text-slate-900">{acc.label}</span>
                  <span className="max-w-full truncate font-mono text-[10px] text-slate-500">
                    {acc.email}
                  </span>
                </button>
              ))}
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
