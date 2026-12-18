import { BarChart3, ChefHat, FileText, Layers, LayoutDashboard, Settings, User } from 'lucide-react';
import { AppShell } from './AppShell';

const ADMIN_NAV = [
  { to: '/admin', label: 'Overview', icon: LayoutDashboard },
  { to: '/admin/queues', label: 'Queues', icon: Layers },
  { to: '/kitchen', label: 'Kitchen', icon: ChefHat },
  { to: '/admin/config', label: 'Configuration', icon: Settings },
  { to: '/admin/analytics', label: 'Analytics', icon: BarChart3 },
  { to: '/admin/bita-logs', label: 'BITA Logs', icon: FileText },
  { to: '/profile', label: 'Profile', icon: User },
];

export function AdminLayout({ children }) {
  return (
    <AppShell roleLabel="Admin" navItems={ADMIN_NAV} variant="sidebar">
      {children}
    </AppShell>
  );
}
