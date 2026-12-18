import { Suspense, lazy, useEffect } from 'react';
import { Link, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { ShieldAlert } from 'lucide-react';
import { getDefaultRouteForRole, useAuth } from '../context/AuthContext';
import { StudentLayout } from '../components/layout/StudentLayout';
import { StaffLayout } from '../components/layout/StaffLayout';
import { KitchenLayout } from '../components/layout/KitchenLayout';
import { AdminLayout } from '../components/layout/AdminLayout';
import { SkeletonLoader } from '../components/common/SkeletonLoader';

const LoginPage = lazy(() =>
  import('../pages/LoginPage').then((m) => ({ default: m.LoginPage }))
);
const DashboardPage = lazy(() =>
  import('../pages/DashboardPage').then((m) => ({ default: m.DashboardPage }))
);
const MenuPage = lazy(() =>
  import('../pages/MenuPage').then((m) => ({ default: m.MenuPage }))
);
const PlannerPage = lazy(() =>
  import('../pages/PlannerPage').then((m) => ({ default: m.PlannerPage }))
);
const CheckoutPage = lazy(() =>
  import('../pages/CheckoutPage').then((m) => ({ default: m.CheckoutPage }))
);
const OrdersListPage = lazy(() =>
  import('../pages/OrdersListPage').then((m) => ({ default: m.OrdersListPage }))
);
const OrderTrackerPage = lazy(() =>
  import('../pages/OrderTrackerPage').then((m) => ({ default: m.OrderTrackerPage }))
);
const RescuePage = lazy(() =>
  import('../pages/RescuePage').then((m) => ({ default: m.RescuePage }))
);
const KitchenPage = lazy(() =>
  import('../pages/KitchenPage').then((m) => ({ default: m.KitchenPage }))
);
const KitchenOrdersPage = lazy(() =>
  import('../pages/KitchenOrdersPage').then((m) => ({ default: m.KitchenOrdersPage }))
);
const AdminOverviewPage = lazy(() =>
  import('../pages/AdminOverviewPage').then((m) => ({ default: m.AdminOverviewPage }))
);
const AdminQueuesPage = lazy(() =>
  import('../pages/AdminQueuesPage').then((m) => ({ default: m.AdminQueuesPage }))
);
const AdminPage = lazy(() =>
  import('../pages/AdminPage').then((m) => ({ default: m.AdminPage }))
);
const ProfilePage = lazy(() =>
  import('../pages/ProfilePage').then((m) => ({ default: m.ProfilePage }))
);

function RoleLayout({ role, children }) {
  switch (String(role || '').toUpperCase()) {
    case 'STAFF':
      return <StaffLayout>{children}</StaffLayout>;
    case 'KITCHEN':
      return <KitchenLayout>{children}</KitchenLayout>;
    case 'ADMIN':
      return <AdminLayout>{children}</AdminLayout>;
    case 'STUDENT':
    default:
      return <StudentLayout>{children}</StudentLayout>;
  }
}

function UnauthorizedView({ role }) {
  const home = getDefaultRouteForRole(role);
  return (
    <RoleLayout role={role}>
      <div className="mx-auto max-w-lg rounded-2xl border border-rose-200 bg-white p-8 text-center shadow-soft">
        <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-rose-50 text-rose-700">
          <ShieldAlert className="h-6 w-6" aria-hidden="true" />
        </div>
        <h1 className="text-xl font-extrabold text-slate-900">Access Restricted</h1>
        <p className="mt-2 text-sm text-slate-600">
          Your current role (<span className="font-semibold">{role}</span>) does not have permission to view this screen.
        </p>
        <Link
          to={home}
          className="mt-5 inline-flex rounded-xl bg-gradient-to-r from-violet-600 to-indigo-600 px-5 py-2.5 text-sm font-bold text-white shadow-sm hover:opacity-95"
        >
          Return to Home
        </Link>
      </div>
    </RoleLayout>
  );
}

function ProtectedRoute({ allowedRoles, title, children }) {
  const { isAuthenticated, role } = useAuth();

  useEffect(() => {
    if (title) {
      document.title = `${title} | SmartCanteen`;
    }
  }, [title]);

  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }

  if (allowedRoles && !allowedRoles.includes(role)) {
    return <UnauthorizedView role={role} />;
  }

  return (
    <RoleLayout role={role}>
      <Suspense fallback={<SkeletonLoader variant="cards" count={3} label="Loading view..." />}>
        {children}
      </Suspense>
    </RoleLayout>
  );
}

function PublicLoginRoute() {
  const { isAuthenticated, role } = useAuth();

  useEffect(() => {
    document.title = 'Sign In | SmartCanteen';
  }, []);

  if (isAuthenticated) {
    return <Navigate to={getDefaultRouteForRole(role)} replace />;
  }
  return (
    <Suspense
      fallback={
        <div className="mx-auto max-w-4xl p-8">
          <SkeletonLoader variant="detail" label="Loading sign-in..." />
        </div>
      }
    >
      <LoginPage />
    </Suspense>
  );
}

function FallbackRedirect() {
  const { isAuthenticated, role } = useAuth();
  const location = useLocation();
  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }
  return <Navigate to={getDefaultRouteForRole(role)} replace />;
}

export function AppRouter() {
  return (
    <Routes>
      <Route path="/login" element={<PublicLoginRoute />} />

      <Route
        path="/dashboard"
        element={
          <ProtectedRoute allowedRoles={['STUDENT', 'STAFF']} title="Dashboard">
            <DashboardPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/menu"
        element={
          <ProtectedRoute allowedRoles={['STUDENT', 'STAFF']} title="Menu">
            <MenuPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/planner"
        element={
          <ProtectedRoute allowedRoles={['STUDENT', 'STAFF']} title="Campus-Time & BITA Planner">
            <PlannerPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/checkout"
        element={
          <ProtectedRoute allowedRoles={['STUDENT', 'STAFF']} title="Checkout">
            <CheckoutPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/orders"
        element={
          <ProtectedRoute allowedRoles={['STUDENT', 'STAFF']} title="My Orders">
            <OrdersListPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/orders/:id"
        element={
          <ProtectedRoute allowedRoles={['STUDENT', 'STAFF']} title="Order Tracker">
            <OrderTrackerPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/rescue"
        element={
          <ProtectedRoute allowedRoles={['STUDENT', 'STAFF', 'ADMIN']} title="Food Rescue">
            <RescuePage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/kitchen"
        element={
          <ProtectedRoute allowedRoles={['KITCHEN', 'ADMIN']} title="Kitchen Board">
            <KitchenPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/kitchen/orders"
        element={
          <ProtectedRoute allowedRoles={['KITCHEN', 'ADMIN']} title="Kitchen Orders">
            <KitchenOrdersPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/admin"
        element={
          <ProtectedRoute allowedRoles={['ADMIN']} title="Admin Overview">
            <AdminOverviewPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/admin/queues"
        element={
          <ProtectedRoute allowedRoles={['ADMIN']} title="Queues & Workload">
            <AdminQueuesPage />
          </ProtectedRoute>
        }
      />

      <Route
        path="/admin/config"
        element={
          <ProtectedRoute allowedRoles={['ADMIN']} title="Admin Configuration">
            <AdminPage initialTab="config" />
          </ProtectedRoute>
        }
      />

      <Route
        path="/admin/analytics"
        element={
          <ProtectedRoute allowedRoles={['ADMIN']} title="Impact Analytics">
            <AdminPage initialTab="analytics" />
          </ProtectedRoute>
        }
      />

      <Route
        path="/admin/bita-logs"
        element={
          <ProtectedRoute allowedRoles={['ADMIN']} title="BITA Logs">
            <AdminPage initialTab="bita" />
          </ProtectedRoute>
        }
      />

      <Route
        path="/profile"
        element={
          <ProtectedRoute
            allowedRoles={['STUDENT', 'STAFF', 'KITCHEN', 'ADMIN']}
            title="Profile"
          >
            <ProfilePage />
          </ProtectedRoute>
        }
      />

      <Route path="*" element={<FallbackRedirect />} />
    </Routes>
  );
}
