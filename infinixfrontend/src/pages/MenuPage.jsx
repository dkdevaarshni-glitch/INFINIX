import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { RefreshCw, Search, ShoppingBag, Utensils } from 'lucide-react';
import { menuService } from '../services/menuService';
import { useCart } from '../context/CartContext';
import { useToast } from '../components/common/Toast';
import { MenuCard } from '../components/menu/MenuCard';
import { SkeletonLoader } from '../components/common/SkeletonLoader';
import { ErrorMessage } from '../components/common/ErrorMessage';
import { EmptyState } from '../components/common/EmptyState';
import { formatPaise } from '../utils/currency';

const AVAILABILITY_FILTERS = [
  { id: 'ALL', label: 'All Items' },
  { id: 'AVAILABLE', label: 'Available Only' },
  { id: 'LOW_STOCK', label: 'Low Stock' },
  { id: 'COOK_TO_ORDER', label: 'Cook-to-Order' },
];

export function MenuPage() {
  const [searchParams] = useSearchParams();
  const initialCat = searchParams.get('category') || 'All';

  const [menuItems, setMenuItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [query, setQuery] = useState('');
  const [selectedCategory, setSelectedCategory] = useState(initialCat);
  const [availabilityFilter, setAvailabilityFilter] = useState('ALL');

  const { items: cartItems, addItem, updateQty, totalCount, totalPaise, openDrawer } = useCart();
  const { showToast } = useToast();

  const loadMenu = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await menuService.getMenu();
      setMenuItems(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const cat = searchParams.get('category');
    if (cat) {
      setSelectedCategory(cat);
    }
  }, [searchParams]);

  useEffect(() => {
    loadMenu();
  }, [loadMenu]);

  const categories = useMemo(() => {
    const unique = Array.from(new Set(menuItems.map((m) => m.category).filter(Boolean)));
    return ['All', ...unique];
  }, [menuItems]);

  const filteredItems = useMemo(() => {
    const q = query.trim().toLowerCase();
    return menuItems.filter((item) => {
      const matchCat = selectedCategory === 'All' || item.category === selectedCategory;
      const matchQuery =
        !q ||
        item.name.toLowerCase().includes(q) ||
        String(item.category || '').toLowerCase().includes(q) ||
        String(item.description || '').toLowerCase().includes(q);

      const isAvail = Boolean(item.is_available && item.stock_available > 0);
      let matchAvail = true;
      if (availabilityFilter === 'AVAILABLE') {
        matchAvail = isAvail;
      } else if (availabilityFilter === 'LOW_STOCK') {
        matchAvail = isAvail && item.stock_available <= 5;
      } else if (availabilityFilter === 'COOK_TO_ORDER') {
        matchAvail = isAvail && Boolean(item.cook_to_order);
      }

      return matchCat && matchQuery && matchAvail;
    });
  }, [menuItems, query, selectedCategory, availabilityFilter]);

  const cartQtyMap = useMemo(() => {
    const map = new Map();
    for (const ci of cartItems) {
      map.set(ci.item_id, ci.qty);
    }
    return map;
  }, [cartItems]);

  const handleAdd = (item) => {
    addItem(item, 1);
    showToast({
      type: 'success',
      title: 'Added to draft cart',
      message: `${item.name} (${formatPaise(item.price_paise)})`,
      duration: 2200,
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-extrabold tracking-tight text-slate-900">
            Canteen Menu
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Pre-order available items and reserve a verified pickup slot before reaching the counter.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={loadMenu}
            disabled={loading}
            className="inline-flex min-h-[42px] items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            Refresh
          </button>
          {totalCount > 0 ? (
            <button
              type="button"
              onClick={openDrawer}
              className="inline-flex min-h-[42px] items-center gap-2 rounded-xl bg-orange-500 px-4 py-2 text-sm font-bold text-white shadow-sm hover:bg-orange-600"
            >
              <ShoppingBag className="h-4 w-4" aria-hidden="true" />
              View Cart ({totalCount}) · {formatPaise(totalPaise)}
            </button>
          ) : null}
        </div>
      </div>

      <search className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-soft">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="relative flex-1">
            <label htmlFor="menu-search" className="visually-hidden">
              Search menu items
            </label>
            <Search
              className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
              aria-hidden="true"
            />
            <input
              id="menu-search"
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search dosa, biryani, coffee..."
              enterKeyHint="search"
              className="min-h-[42px] w-full rounded-xl border border-slate-300 pl-10 pr-3.5 text-sm text-slate-900 focus:border-violet-600 focus:outline-none"
            />
          </div>

          <div className="flex items-center gap-2">
            <label htmlFor="availability-filter" className="text-xs font-semibold text-slate-600">
              Availability:
            </label>
            <select
              id="availability-filter"
              value={availabilityFilter}
              onChange={(e) => setAvailabilityFilter(e.target.value)}
              className="min-h-[42px] rounded-xl border border-slate-300 bg-white px-3 text-xs font-semibold text-slate-800"
            >
              {AVAILABILITY_FILTERS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter by category">
          {categories.map((cat) => (
            <button
              key={cat}
              type="button"
              onClick={() => setSelectedCategory(cat)}
              aria-pressed={selectedCategory === cat}
              className={`rounded-xl px-3 py-2 text-xs font-semibold transition-colors ${
                selectedCategory === cat
                  ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white'
                  : 'bg-slate-100 text-slate-700 hover:bg-violet-50 hover:text-violet-800'
              }`}
            >
              {cat}
            </button>
          ))}
        </div>
      </search>

      {loading ? <SkeletonLoader variant="cards" count={6} label="Loading menu..." /> : null}

      {!loading && error ? (
        <ErrorMessage error={error} title="Unable to load menu" onRetry={loadMenu} />
      ) : null}

      {!loading && !error && filteredItems.length === 0 ? (
        <EmptyState
          icon={Utensils}
          title="No matching menu items"
          description="Try clearing your search or availability filter, or refreshing menu stock."
          action={
            query || selectedCategory !== 'All' || availabilityFilter !== 'ALL' ? (
              <button
                type="button"
                onClick={() => {
                  setQuery('');
                  setSelectedCategory('All');
                  setAvailabilityFilter('ALL');
                }}
                className="rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-2 text-sm font-semibold text-white"
              >
                Reset filters
              </button>
            ) : null
          }
        />
      ) : null}

      {!loading && !error && filteredItems.length > 0 ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {filteredItems.map((item) => (
            <MenuCard
              key={item.id}
              item={item}
              cartQty={cartQtyMap.get(item.id) || 0}
              onAdd={handleAdd}
              onUpdateQty={updateQty}
            />
          ))}
        </div>
      ) : null}

      {totalCount > 0 ? (
        <div className="sticky bottom-20 z-20 flex items-center justify-between rounded-2xl bg-gradient-to-r from-violet-700 to-indigo-700 px-4 py-3 text-white shadow-lg sm:hidden">
          <div>
            <p className="text-xs text-indigo-100">{totalCount} item(s) in draft cart</p>
            <p className="text-base font-extrabold">{formatPaise(totalPaise)}</p>
          </div>
          <Link
            to="/checkout"
            className="rounded-xl bg-orange-500 px-4 py-2.5 text-sm font-bold text-white hover:bg-orange-600"
          >
            Checkout
          </Link>
        </div>
      ) : null}
    </div>
  );
}
