import { ChefHat, ClipboardList, User } from 'lucide-react';
import { AppShell } from './AppShell';

const KITCHEN_NAV = [
  { to: '/kitchen', label: 'Kitchen Board', icon: ChefHat },
  { to: '/kitchen/orders', label: 'Orders', icon: ClipboardList },
  { to: '/profile', label: 'Profile', icon: User },
];

export function KitchenLayout({ children }) {
  return (
    <AppShell roleLabel="Kitchen Ops" navItems={KITCHEN_NAV} variant="sidebar">
      {children}
    </AppShell>
  );
}
