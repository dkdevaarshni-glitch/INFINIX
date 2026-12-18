import { useState } from 'react';
import { NavLink, useNavigate } from 'react-router-dom';
import { LogOut, Menu as MenuIcon, ShoppingBag, UtensilsCrossed, X } from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import { useCart } from '../../context/CartContext';

export function AppShell({
  roleLabel,
  navItems,
  mobileBottomNavItems = null,
  variant = 'top',
  showCart = false,
  children,
  floatingSlot = null,
}) {
  const { user, logout } = useAuth();
  const { totalCount, openDrawer } = useCart();
  const navigate = useNavigate();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const handleLogout = () => {
    logout();
    navigate('/login', { replace: true });
  };

  const bottomItems = mobileBottomNavItems || navItems.slice(0, 5);

  if (variant === 'sidebar') {
    return (
      <div className="min-h-screen bg-canteen-bg text-canteen-ink flex flex-col md:flex-row">
        <a
          href="#main-content"
          className="visually-hidden rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white focus:fixed focus:left-4 focus:top-4 focus:z-50"
        >
          Skip to main content
        </a>

        {/* Desktop Deep Indigo-950 Sidebar */}
        <aside className="hidden md:fixed md:inset-y-0 md:left-0 md:z-30 md:flex md:w-64 md:flex-col bg-indigo-950 text-indigo-100 shadow-xl">
          <div className="flex items-center gap-3 border-b border-indigo-900/80 px-5 py-5">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 to-indigo-500 text-white shadow-sm">
              <UtensilsCrossed className="h-5 w-5" aria-hidden="true" />
            </div>
            <div className="min-w-0">
              <span className="block truncate text-base font-extrabold tracking-tight text-white">
                SmartCanteen
              </span>
              <span className="mt-0.5 inline-flex rounded-full bg-indigo-800/80 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-sky-200">
                {roleLabel}
              </span>
            </div>
          </div>

          <nav aria-label="Sidebar Primary" className="flex-1 space-y-1 overflow-y-auto px-3 py-4">
            {navItems.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.to === '/admin' || item.to === '/kitchen'}
                className={({ isActive }) =>
                  `flex items-center gap-3 rounded-xl px-3.5 py-2.5 text-sm font-semibold transition-colors ${
                    isActive
                      ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white shadow-sm'
                      : 'text-indigo-200 hover:bg-indigo-900/60 hover:text-white'
                  }`
                }
              >
                {item.icon ? <item.icon className="h-4 w-4 shrink-0" aria-hidden="true" /> : null}
                <span>{item.label}</span>
              </NavLink>
            ))}
          </nav>

          <div className="border-t border-indigo-900/80 p-4">
            {user?.name ? (
              <div className="mb-3 px-1">
                <p className="truncate text-sm font-bold text-white">{user.name}</p>
                <p className="truncate text-xs text-indigo-300">{user.email}</p>
              </div>
            ) : null}
            <button
              type="button"
              onClick={handleLogout}
              className="flex min-h-[42px] w-full items-center justify-center gap-2 rounded-xl border border-indigo-800 bg-indigo-900/60 px-3 py-2 text-sm font-semibold text-indigo-100 transition-colors hover:bg-rose-600 hover:border-rose-500 hover:text-white"
            >
              <LogOut className="h-4 w-4" aria-hidden="true" />
              <span>Logout</span>
            </button>
          </div>
        </aside>

        {/* Mobile Header for Sidebar Variant */}
        <header className="sticky top-0 z-30 border-b border-indigo-900 bg-indigo-950 text-white md:hidden">
          <div className="flex items-center justify-between px-4 py-3">
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-violet-500 to-indigo-500 text-white">
                <UtensilsCrossed className="h-4 w-4" aria-hidden="true" />
              </div>
              <div>
                <span className="text-sm font-extrabold">SmartCanteen</span>
                <span className="ml-2 rounded-full bg-indigo-800 px-2 py-0.5 text-[10px] font-bold uppercase text-sky-200">
                  {roleLabel}
                </span>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setMobileMenuOpen((prev) => !prev)}
              aria-expanded={mobileMenuOpen}
              aria-label={mobileMenuOpen ? 'Close navigation menu' : 'Open navigation menu'}
              className="inline-flex min-h-[40px] min-w-[40px] items-center justify-center rounded-xl border border-indigo-800 text-indigo-100 hover:bg-indigo-900"
            >
              {mobileMenuOpen ? (
                <X className="h-5 w-5" aria-hidden="true" />
              ) : (
                <MenuIcon className="h-5 w-5" aria-hidden="true" />
              )}
            </button>
          </div>

          {mobileMenuOpen ? (
            <nav aria-label="Mobile" className="border-t border-indigo-900 bg-indigo-950 px-4 py-3">
              <div className="flex flex-col gap-1">
                {navItems.map((item) => (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.to === '/admin' || item.to === '/kitchen'}
                    onClick={() => setMobileMenuOpen(false)}
                    className={({ isActive }) =>
                      `flex items-center gap-2.5 rounded-xl px-3.5 py-2.5 text-sm font-semibold ${
                        isActive
                          ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white'
                          : 'text-indigo-200 hover:bg-indigo-900'
                      }`
                    }
                  >
                    {item.icon ? <item.icon className="h-4 w-4" aria-hidden="true" /> : null}
                    <span>{item.label}</span>
                  </NavLink>
                ))}
                <button
                  type="button"
                  onClick={handleLogout}
                  className="mt-1 flex items-center gap-2 rounded-xl border border-indigo-800 px-3.5 py-2.5 text-left text-sm font-semibold text-rose-300 hover:bg-rose-950"
                >
                  <LogOut className="h-4 w-4" aria-hidden="true" />
                  <span>Logout</span>
                </button>
              </div>
            </nav>
          ) : null}
        </header>

        <main
          id="main-content"
          tabIndex={-1}
          className="flex-1 md:pl-64"
        >
          <div className="mx-auto w-full max-w-7xl px-4 py-6 sm:px-6 lg:px-8">
            {children}
          </div>
        </main>

        {floatingSlot}
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-canteen-bg text-canteen-ink flex flex-col">
      <a
        href="#main-content"
        className="visually-hidden rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white focus:fixed focus:left-4 focus:top-4 focus:z-50"
      >
        Skip to main content
      </a>

      <header className="sticky top-0 z-30 border-b border-slate-200/80 bg-white/90 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-violet-600 to-indigo-600 text-white shadow-soft">
              <UtensilsCrossed className="h-5 w-5" aria-hidden="true" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="text-base font-extrabold tracking-tight text-slate-900">
                  SmartCanteen
                </span>
                <span className="rounded-full bg-violet-100 px-2.5 py-0.5 text-[11px] font-bold uppercase tracking-wide text-violet-800">
                  {roleLabel}
                </span>
              </div>
              {user?.name ? (
                <p className="text-xs text-slate-500">
                  {user.name} <span className="hidden sm:inline">({user.email})</span>
                </p>
              ) : null}
            </div>
          </div>

          <nav aria-label="Primary" className="hidden items-center gap-1 md:flex">
            {navItems.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) =>
                  `inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-sm font-semibold transition-all ${
                    isActive
                      ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white shadow-sm'
                      : 'text-slate-600 hover:bg-violet-50 hover:text-violet-800'
                  }`
                }
              >
                {item.icon ? <item.icon className="h-4 w-4" aria-hidden="true" /> : null}
                <span>{item.label}</span>
              </NavLink>
            ))}
          </nav>

          <div className="flex items-center gap-2">
            {showCart ? (
              <button
                type="button"
                onClick={openDrawer}
                aria-label={`Open cart (${totalCount} items)`}
                className="relative inline-flex min-h-[42px] items-center gap-2 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-sm font-semibold text-slate-800 shadow-sm transition-colors hover:border-violet-300 hover:bg-violet-50/50"
              >
                <ShoppingBag className="h-4 w-4 text-violet-600" aria-hidden="true" />
                <span className="hidden sm:inline">Cart</span>
                <span
                  className={`inline-flex h-5 min-w-[20px] items-center justify-center rounded-full px-1.5 text-xs font-bold text-white transition-transform ${
                    totalCount > 0 ? 'scale-105 bg-orange-500' : 'bg-slate-400'
                  }`}
                >
                  {totalCount}
                </span>
              </button>
            ) : null}

            <button
              type="button"
              onClick={handleLogout}
              className="hidden min-h-[42px] items-center gap-1.5 rounded-xl border border-slate-200 px-3 py-2 text-sm font-semibold text-slate-600 transition-colors hover:bg-slate-100 hover:text-slate-900 md:inline-flex"
            >
              <LogOut className="h-4 w-4" aria-hidden="true" />
              <span>Logout</span>
            </button>

            <button
              type="button"
              onClick={() => setMobileMenuOpen((prev) => !prev)}
              aria-expanded={mobileMenuOpen}
              aria-label={mobileMenuOpen ? 'Close navigation menu' : 'Open navigation menu'}
              className="inline-flex min-h-[42px] min-w-[42px] items-center justify-center rounded-xl border border-slate-200 text-slate-700 hover:bg-slate-100 md:hidden"
            >
              {mobileMenuOpen ? (
                <X className="h-5 w-5" aria-hidden="true" />
              ) : (
                <MenuIcon className="h-5 w-5" aria-hidden="true" />
              )}
            </button>
          </div>
        </div>

        {mobileMenuOpen ? (
          <nav
            aria-label="Mobile"
            className="border-t border-slate-200 bg-white px-4 py-3 md:hidden"
          >
            <div className="flex flex-col gap-1.5">
              {navItems.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  onClick={() => setMobileMenuOpen(false)}
                  className={({ isActive }) =>
                    `flex items-center gap-2 rounded-xl px-3.5 py-2.5 text-sm font-semibold ${
                      isActive
                        ? 'bg-gradient-to-r from-violet-600 to-indigo-600 text-white'
                        : 'text-slate-700 hover:bg-violet-50'
                    }`
                  }
                >
                  {item.icon ? <item.icon className="h-4 w-4" aria-hidden="true" /> : null}
                  <span>{item.label}</span>
                </NavLink>
              ))}
              <button
                type="button"
                onClick={handleLogout}
                className="mt-1 flex items-center gap-2 rounded-xl border border-slate-200 px-3.5 py-2.5 text-left text-sm font-semibold text-rose-700 hover:bg-rose-50"
              >
                <LogOut className="h-4 w-4" aria-hidden="true" />
                <span>Logout</span>
              </button>
            </div>
          </nav>
        ) : null}
      </header>

      <main
        id="main-content"
        tabIndex={-1}
        className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 pb-24 sm:px-6 md:pb-8"
      >
        {user?.reliability_notice ? (
          <div
            role="status"
            className="mb-5 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-950 shadow-sm"
          >
            <span className="font-bold">Account Notice: </span>
            {user.reliability_notice}
          </div>
        ) : null}
        {children}
      </main>

      {/* Mobile Bottom Tab Navigation */}
      <nav
        aria-label="Mobile Quick Navigation"
        className="fixed inset-x-0 bottom-0 z-30 border-t border-slate-200 bg-white/95 backdrop-blur-md md:hidden"
      >
        <div className="grid grid-cols-5 gap-1 px-2 py-1.5">
          {bottomItems.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              className={({ isActive }) =>
                `flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[11px] font-semibold transition-colors ${
                  isActive
                    ? 'bg-violet-50 text-violet-700'
                    : 'text-slate-500 hover:text-slate-800'
                }`
              }
            >
              {item.icon ? <item.icon className="h-4 w-4" aria-hidden="true" /> : null}
              <span className="truncate max-w-full px-1">{item.shortLabel || item.label}</span>
            </NavLink>
          ))}
        </div>
      </nav>

      {floatingSlot}
    </div>
  );
}
