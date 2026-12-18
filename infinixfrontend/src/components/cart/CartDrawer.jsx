import { useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import { Minus, Plus, ShoppingBag, Trash2, X } from 'lucide-react';
import { useCart } from '../../context/CartContext';
import { formatPaise } from '../../utils/currency';

export function CartDrawer() {
  const {
    items,
    totalPaise,
    isDrawerOpen,
    closeDrawer,
    updateQty,
    removeItem,
    clearCart,
  } = useCart();
  const navigate = useNavigate();
  const dialogRef = useRef(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (isDrawerOpen && !dialog.open) {
      dialog.showModal();
    } else if (!isDrawerOpen && dialog.open) {
      dialog.close();
    }
  }, [isDrawerOpen]);

  const handleCheckout = () => {
    closeDrawer();
    navigate('/checkout');
  };

  return (
    <dialog
      ref={dialogRef}
      closedby="any"
      onClose={closeDrawer}
      aria-labelledby="cart-drawer-title"
      className="m-0 ml-auto h-full max-h-none w-full max-w-md border-l border-slate-200 bg-white p-0 text-slate-900 shadow-2xl"
    >
      <div className="flex h-full flex-col">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-violet-100 text-violet-700">
              <ShoppingBag className="h-5 w-5" aria-hidden="true" />
            </div>
            <h1 id="cart-drawer-title" className="text-lg font-extrabold text-slate-900">
              Your Draft Cart
            </h1>
          </div>
          <button
            type="button"
            onClick={closeDrawer}
            aria-label="Close cart drawer"
            className="rounded-xl p-2 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
          >
            <X className="h-5 w-5" aria-hidden="true" />
          </button>
        </div>

        <div className="border-b border-sky-200 bg-sky-50 px-5 py-2.5 text-xs font-medium text-sky-900">
          Draft items only. Availability and pickup slot capacity are verified by the backend during checkout.
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {items.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center py-12 text-center">
              <ShoppingBag className="mb-3 h-10 w-10 text-slate-300" aria-hidden="true" />
              <p className="text-sm font-bold text-slate-800">Your cart is empty</p>
              <p className="mt-1 text-xs text-slate-500">
                Add available dishes from the menu to start pre-ordering.
              </p>
            </div>
          ) : (
            <ul className="space-y-3">
              {items.map((item) => {
                const subtotal = item.price_paise * item.qty;
                return (
                  <li
                    key={item.item_id}
                    className="rounded-2xl border border-slate-200 bg-canteen-bg p-3.5"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <p className="text-sm font-bold text-slate-900">{item.name}</p>
                        <p className="text-xs text-slate-600">
                          {formatPaise(item.price_paise)} each
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => removeItem(item.item_id)}
                        aria-label={`Remove ${item.name} from cart`}
                        className="rounded-lg p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                      >
                        <Trash2 className="h-4 w-4" aria-hidden="true" />
                      </button>
                    </div>

                    <div className="mt-3 flex items-center justify-between">
                      <div className="inline-flex items-center rounded-xl border border-slate-300 bg-white">
                        <button
                          type="button"
                          onClick={() => updateQty(item.item_id, item.qty - 1)}
                          aria-label={`Decrease quantity of ${item.name}`}
                          className="p-2 text-slate-700 hover:bg-slate-100"
                        >
                          <Minus className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                        <span className="min-w-[2rem] text-center text-sm font-bold">
                          {item.qty}
                        </span>
                        <button
                          type="button"
                          onClick={() => updateQty(item.item_id, item.qty + 1)}
                          disabled={item.qty >= item.stock_available}
                          aria-label={`Increase quantity of ${item.name}`}
                          className="p-2 text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      </div>
                      <p className="text-sm font-extrabold text-violet-700">
                        {formatPaise(subtotal)}
                      </p>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        <div className="border-t border-slate-200 bg-white p-5">
          <div className="mb-4 flex items-center justify-between text-base font-extrabold text-slate-900">
            <span>Total</span>
            <span className="text-violet-700">{formatPaise(totalPaise)}</span>
          </div>
          <div className="flex gap-2">
            {items.length > 0 ? (
              <button
                type="button"
                onClick={clearCart}
                className="rounded-xl border border-slate-300 px-4 py-3 text-sm font-semibold text-slate-700 hover:bg-slate-100"
              >
                Clear
              </button>
            ) : null}
            <button
              type="button"
              onClick={handleCheckout}
              disabled={items.length === 0}
              className="flex-1 rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-3 text-sm font-bold text-white shadow-sm transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:from-slate-300 disabled:to-slate-300"
            >
              Proceed to Checkout
            </button>
          </div>
        </div>
      </div>
    </dialog>
  );
}
