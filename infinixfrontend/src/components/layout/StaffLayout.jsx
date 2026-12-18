import { CalendarClock, ClipboardList, Leaf, LayoutDashboard, User, Utensils } from 'lucide-react';
import { AppShell } from './AppShell';
import { CartDrawer } from '../cart/CartDrawer';
import { ChatPanel } from '../assistant/ChatPanel';

const STAFF_NAV = [
  { to: '/dashboard', label: 'Dashboard', shortLabel: 'Home', icon: LayoutDashboard },
  { to: '/menu', label: 'Menu', shortLabel: 'Menu', icon: Utensils },
  { to: '/planner', label: 'Planner', shortLabel: 'Planner', icon: CalendarClock },
  { to: '/orders', label: 'My Orders', shortLabel: 'Orders', icon: ClipboardList },
  { to: '/rescue', label: 'Food Rescue', shortLabel: 'Rescue', icon: Leaf },
  { to: '/profile', label: 'Profile', shortLabel: 'Profile', icon: User },
];

const STAFF_MOBILE_TABS = [
  STAFF_NAV[0],
  STAFF_NAV[1],
  STAFF_NAV[2],
  STAFF_NAV[3],
  STAFF_NAV[4],
];

export function StaffLayout({ children }) {
  return (
    <AppShell
      roleLabel="Staff Priority"
      navItems={STAFF_NAV}
      mobileBottomNavItems={STAFF_MOBILE_TABS}
      variant="top"
      showCart
      floatingSlot={
        <>
          <CartDrawer />
          <ChatPanel />
        </>
      }
    >
      {children}
    </AppShell>
  );
}
