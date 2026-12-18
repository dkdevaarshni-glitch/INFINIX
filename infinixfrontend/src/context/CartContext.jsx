import { createContext, useCallback, useContext, useMemo, useState } from 'react';

const CartContext = createContext(null);

export function CartProvider({ children }) {
  const [items, setItems] = useState([]);
  const [isDrawerOpen, setIsDrawerOpen] = useState(false);

  const addItem = useCallback((menuItem, qty = 1) => {
    if (!menuItem || !menuItem.is_available || menuItem.stock_available <= 0) {
      return;
    }
    setItems((prev) => {
      const existing = prev.find((i) => i.item_id === menuItem.id);
      if (existing) {
        const nextQty = Math.min(existing.qty + qty, menuItem.stock_available);
        return prev.map((i) =>
          i.item_id === menuItem.id
            ? {
                ...i,
                qty: nextQty,
                stock_available: menuItem.stock_available,
                price_paise: menuItem.price_paise,
              }
            : i
        );
      }
      return [
        ...prev,
        {
          item_id: menuItem.id,
          name: menuItem.name,
          category: menuItem.category,
          price_paise: menuItem.price_paise,
          stock_available: menuItem.stock_available,
          cook_to_order: Boolean(menuItem.cook_to_order),
          qty: Math.min(qty, menuItem.stock_available),
        },
      ];
    });
  }, []);

  const updateQty = useCallback((itemId, nextQty) => {
    setItems((prev) => {
      if (nextQty <= 0) {
        return prev.filter((i) => i.item_id !== itemId);
      }
      return prev.map((i) =>
        i.item_id === itemId
          ? {
              ...i,
              qty:
                typeof i.stock_available === 'number'
                  ? Math.min(nextQty, i.stock_available)
                  : nextQty,
            }
          : i
      );
    });
  }, []);

  const removeItem = useCallback((itemId) => {
    setItems((prev) => prev.filter((i) => i.item_id !== itemId));
  }, []);

  const clearCart = useCallback(() => {
    setItems([]);
  }, []);

  const totalPaise = useMemo(
    () => items.reduce((sum, item) => sum + item.price_paise * item.qty, 0),
    [items]
  );

  const totalCount = useMemo(
    () => items.reduce((sum, item) => sum + item.qty, 0),
    [items]
  );

  const value = useMemo(
    () => ({
      items,
      totalPaise,
      totalCount,
      isDrawerOpen,
      openDrawer: () => setIsDrawerOpen(true),
      closeDrawer: () => setIsDrawerOpen(false),
      addItem,
      updateQty,
      removeItem,
      clearCart,
    }),
    [items, totalPaise, totalCount, isDrawerOpen, addItem, updateQty, removeItem, clearCart]
  );

  return <CartContext.Provider value={value}>{children}</CartContext.Provider>;
}

export function useCart() {
  const ctx = useContext(CartContext);
  if (!ctx) {
    throw new Error('useCart must be used inside CartProvider');
  }
  return ctx;
}
