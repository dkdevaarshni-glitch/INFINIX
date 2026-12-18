import { useState } from 'react';
import { Check, Coffee, Flame, Minus, Plus, UtensilsCrossed } from 'lucide-react';
import { formatPaise } from '../../utils/currency';

function getAvailabilityBadge(item) {
  if (!item.is_available || item.stock_available <= 0) {
    return {
      label: 'Out of stock',
      classes: 'bg-rose-50 text-rose-800 border-rose-200',
    };
  }
  if (item.stock_available <= 5) {
    return {
      label: 'Low stock',
      classes: 'bg-amber-50 text-amber-800 border-amber-200',
    };
  }
  return {
    label: 'Available',
    classes: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  };
}

export function MenuCard({ item, cartQty = 0, onAdd, onUpdateQty }) {
  const [justAdded, setJustAdded] = useState(false);
  const badge = getAvailabilityBadge(item);
  const isOutOfStock = !item.is_available || item.stock_available <= 0;
  const maxReached = !isOutOfStock && cartQty >= item.stock_available;
  const Icon = item.category === 'Beverages' ? Coffee : UtensilsCrossed;

  const handleAddClick = () => {
    onAdd(item);
    setJustAdded(true);
    setTimeout(() => setJustAdded(false), 600);
  };

  return (
    <article className="group flex flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-soft transition-all duration-200 hover:-translate-y-0.5 hover:border-violet-300">
      <div className="relative flex h-36 items-center justify-center bg-gradient-to-br from-violet-100 via-indigo-50 to-sky-100 px-4">
        <div className="flex h-16 w-16 items-center justify-center rounded-2xl bg-white text-violet-600 shadow-sm transition-transform duration-200 group-hover:scale-105">
          <Icon className="h-8 w-8" aria-hidden="true" />
        </div>
        <span className="absolute left-3 top-3 rounded-full bg-white/95 px-2.5 py-1 text-xs font-bold text-slate-700 shadow-sm">
          {item.category}
        </span>
        {item.cook_to_order ? (
          <span className="absolute right-3 top-3 inline-flex items-center gap-1 rounded-full border border-orange-200 bg-orange-50 px-2.5 py-1 text-xs font-semibold text-orange-800">
            <Flame className="h-3.5 w-3.5" aria-hidden="true" />
            Cook-to-order
          </span>
        ) : null}
      </div>

      <div className="flex flex-1 flex-col p-4">
        <div className="flex items-start justify-between gap-2">
          <h2 className="text-base font-bold text-slate-900">{item.name}</h2>
          <span className="shrink-0 text-base font-extrabold text-violet-700">
            {formatPaise(item.price_paise)}
          </span>
        </div>

        {item.description ? (
          <p className="mt-1 text-xs text-slate-600">{item.description}</p>
        ) : null}

        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold ${badge.classes}`}
          >
            {badge.label}
          </span>
          <span className="text-xs font-medium text-slate-500">
            Stock: {item.stock_available}
          </span>
        </div>

        <div className="mt-auto pt-4">
          {!isOutOfStock && cartQty > 0 && typeof onUpdateQty === 'function' ? (
            <div className="flex items-center justify-between gap-2">
              <div className="inline-flex flex-1 items-center justify-between rounded-xl border border-violet-300 bg-violet-50 px-2 py-1">
                <button
                  type="button"
                  onClick={() => onUpdateQty(item.id, cartQty - 1)}
                  aria-label={`Decrease quantity of ${item.name}`}
                  className="flex h-9 w-9 items-center justify-center rounded-lg text-violet-900 hover:bg-violet-100"
                >
                  <Minus className="h-4 w-4" aria-hidden="true" />
                </button>
                <span className="text-sm font-bold text-violet-900">
                  {cartQty} in cart
                </span>
                <button
                  type="button"
                  disabled={maxReached}
                  onClick={() => onUpdateQty(item.id, cartQty + 1)}
                  aria-label={`Increase quantity of ${item.name}`}
                  className="flex h-9 w-9 items-center justify-center rounded-lg text-violet-900 hover:bg-violet-100 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              onClick={handleAddClick}
              disabled={isOutOfStock || maxReached}
              className="inline-flex min-h-[44px] w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-2.5 text-sm font-bold text-white shadow-sm transition-all hover:opacity-95 disabled:cursor-not-allowed disabled:from-slate-200 disabled:to-slate-200 disabled:text-slate-500 disabled:shadow-none"
            >
              {justAdded ? (
                <>
                  <Check className="h-4 w-4" aria-hidden="true" />
                  Added!
                </>
              ) : (
                <>
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  {isOutOfStock ? 'Out of stock' : 'Add to cart'}
                </>
              )}
            </button>
          )}
        </div>
      </div>
    </article>
  );
}
