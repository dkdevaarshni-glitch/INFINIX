import { CalendarClock, ClipboardList, Leaf, LayoutDashboard, User, Utensils } from 'lucide-react';
import { AppShell } from './AppShell';
import { CartDrawer } from '../cart/CartDrawer';
import { ChatPanel } from '../assistant/ChatPanel';

const STUDENT_NAV = [
  { to: '/dashboard', label: 'Dashboard', shortLabel: 'Home', icon: LayoutDashboard },
  { to: '/menu', label: 'Menu', shortLabel: 'Menu', icon: Utensils },
  { to: '/planner', label: 'Planner', shortLabel: 'Planner', icon: CalendarClock },
  { to: '/orders', label: 'My Orders', shortLabel: 'Orders', icon: ClipboardList },
  { to: '/rescue', label: 'Food Rescue', shortLabel: 'Rescue', icon: Leaf },
  { to: '/profile', label: 'Profile', shortLabel: 'Profile', icon: User },
];

const STUDENT_MOBILE_TABS = [
  STUDENT_NAV[0],
  STUDENT_NAV[1],
  STUDENT_NAV[2],
  STUDENT_NAV[3],
  STUDENT_NAV[4],
];

export function StudentLayout({ children }) {
  return (
    <AppShell
      roleLabel="Student"
      navItems={STUDENT_NAV}
      mobileBottomNavItems={STUDENT_MOBILE_TABS}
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
