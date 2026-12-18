import { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, Clock, Leaf, Loader2, RefreshCw, ShieldCheck } from 'lucide-react';
import { rescueService } from '../services/rescueService';
import { createIdempotencyKey } from '../services/apiClient';
import { formatPaise } from '../utils/currency';
import { formatCountdown, formatLocalTime, getRemainingMs } from '../utils/dateTime';
import { useToast } from '../components/common/Toast';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { EmptyState } from '../components/common/EmptyState';

export function RescuePage() {
  const [offers, setOffers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [claimError, setClaimError] = useState(null);
  const [claimingId, setClaimingId] = useState(null);
  const [lastClaim, setLastClaim] = useState(null);
  const [, setTick] = useState(0);

  const claimIdemKeysRef = useRef(new Map());
  const { showToast } = useToast();

  const loadOffers = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await rescueService.getOffers();
      setOffers(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadOffers();
  }, [loadOffers]);

  useEffect(() => {
    if (offers.length === 0) return undefined;
    const interval = setInterval(() => {
      setTick((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(interval);
  }, [offers.length]);

  const handleClaim = async (offer) => {
    if (claimingId) return;
    setClaimError(null);
    setClaimingId(offer.id);

    let key = claimIdemKeysRef.current.get(offer.id);
    if (!key) {
      key = createIdempotencyKey();
      claimIdemKeysRef.current.set(offer.id, key);
    }

    try {
      const result = await rescueService.claimOffer(offer.id, key);
      claimIdemKeysRef.current.delete(offer.id);
      setLastClaim({
        claim_id: result.claim_id,
        status: result.status,
        item_name: offer.item_name,
        price_paise: offer.price_paise,
      });
      showToast({
        type: 'success',
        title: 'Rescue offer claimed',
        message: `${offer.item_name} (${result.claim_id})`,
      });
      await loadOffers();
    } catch (err) {
      setClaimError(err);
      if (err?.code === 'OFFER_TAKEN' || err?.code === 'OFFER_EXPIRED') {
        claimIdemKeysRef.current.delete(offer.id);
        await loadOffers();
      } else if (err?.code && err.code !== 'NETWORK_ERROR' && err.code !== 'TIMEOUT') {
        claimIdemKeysRef.current.delete(offer.id);
      }
    } finally {
      setClaimingId(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
            Food Rescue &amp; Surplus Offers
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Claim surplus or uncollected canteen items verified by the backend before food-safety expiration.
          </p>
        </div>
        <button
          type="button"
          onClick={loadOffers}
          disabled={loading}
          className="inline-flex min-h-[42px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
          Refresh Offers
        </button>
      </div>

      {lastClaim ? (
        <div
          role="status"
          className="flex items-start gap-3 rounded-2xl border border-emerald-200 bg-emerald-50 p-4 text-emerald-950 shadow-sm"
        >
          <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-700" aria-hidden="true" />
          <div>
            <p className="text-sm font-bold">
              Claim confirmed: {lastClaim.item_name} ({formatPaise(lastClaim.price_paise)})
            </p>
            <p className="mt-0.5 font-mono text-xs text-emerald-800">
              Claim ID: {lastClaim.claim_id} · Status: {lastClaim.status}
            </p>
          </div>
        </div>
      ) : null}

      {claimError ? (
        <ErrorMessage error={claimError} title="Could not claim rescue offer" />
      ) : null}

      {loading ? <SkeletonLoader variant="cards" count={3} label="Loading rescue offers..." /> : null}

      {!loading && error ? (
        <ErrorMessage error={error} title="Unable to load rescue offers" onRetry={loadOffers} />
      ) : null}

      {!loading && !error && offers.length === 0 ? (
        <EmptyState
          icon={Leaf}
          title="No active rescue offers right now"
          description="Check back near the end of campus breaks for surplus food rescue offers."
        />
      ) : null}

      {!loading && !error && offers.length > 0 ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {offers.map((offer) => {
            const isClaiming = claimingId === offer.id;
            const remainingMs = getRemainingMs(offer.expires_at);
            const isExpiredLocally = remainingMs <= 0;

            return (
              <article
                key={offer.id}
                className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-5 shadow-soft"
              >
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <h2 className="text-base font-bold text-slate-900">{offer.item_name}</h2>
                    <span className="shrink-0 rounded-full border border-sky-200 bg-sky-50 px-2.5 py-0.5 text-xs font-bold text-sky-900">
                      Qty: {offer.qty}
                    </span>
                  </div>

                  <p className="mt-2 text-2xl font-black text-violet-700">
                    {formatPaise(offer.price_paise)}
                  </p>

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl bg-canteen-bg px-3 py-2 text-xs">
                    <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
                      <Clock className="h-3.5 w-3.5 text-amber-600" aria-hidden="true" />
                      Expires {formatLocalTime(offer.expires_at)}
                    </span>
                    <span
                      className={`font-mono font-bold ${
                        isExpiredLocally ? 'text-rose-700' : 'text-amber-700'
                      }`}
                    >
                      {isExpiredLocally ? 'EXPIRED' : formatCountdown(remainingMs)}
                    </span>
                  </div>

                  {offer.food_safety_verified || offer.no_show_info || offer.holding_period_min ? (
                    <div className="mt-2.5 flex flex-wrap gap-1.5 text-[11px] text-slate-600">
                      {offer.food_safety_verified ? (
                        <span className="inline-flex items-center gap-1 rounded bg-emerald-50 px-2 py-0.5 font-semibold text-emerald-900">
                          <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                          Safety Verified
                        </span>
                      ) : null}
                      {offer.holding_period_min ? (
                        <span className="rounded bg-slate-100 px-2 py-0.5">
                          Hold: {offer.holding_period_min}m
                        </span>
                      ) : null}
                    </div>
                  ) : null}
                </div>

                <button
                  type="button"
                  disabled={Boolean(claimingId)}
                  onClick={() => handleClaim(offer)}
                  className="mt-5 flex min-h-[46px] w-full items-center justify-center gap-2 rounded-xl bg-orange-500 px-4 py-2.5 text-sm font-bold text-white shadow-sm hover:bg-orange-600 disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {isClaiming ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                      Claiming...
                    </>
                  ) : (
                    'Claim Rescue Offer'
                  )}
                </button>
              </article>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}
