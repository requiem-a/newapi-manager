import { Navigate, createBrowserRouter, useLocation } from "react-router-dom";

import { AnonymousBoundary, AuthBoundary } from "@/app/auth-boundary";
import { DeferredAppShell, DeferredCheckinPage, DeferredDashboardPage, DeferredKeysPage, DeferredPricingPage, DeferredSettingsPage, DeferredSitesPage, DeferredUsagePage } from "@/app/deferred-pages";
import { LoginPage } from "@/features/auth/login-page";
import { RouteErrorPage } from "@/app/route-error-page";

export const router = createBrowserRouter([
  {
    element: <AnonymousBoundary />,
    errorElement: <RouteErrorPage />,
    children: [{ path: "/login", element: <LoginPage /> }],
  },
  {
    element: <AuthBoundary />,
    errorElement: <RouteErrorPage />,
    children: [
      {
        element: <DeferredAppShell />,
        children: [
          { index: true, element: <Navigate to="/sites" replace /> },
          { path: "/dashboard", element: <DeferredDashboardPage /> },
          {
            path: "/accounts",
            Component: function AccountsRedirect() {
              const { search, hash } = useLocation();
              return <Navigate to={{ pathname: "/sites", search, hash }} replace />;
            },
          },
          { path: "/checkin", element: <DeferredCheckinPage /> },
          { path: "/pricing", element: <DeferredPricingPage /> },
          { path: "/keys", element: <DeferredKeysPage /> },
          { path: "/usage", element: <DeferredUsagePage /> },
          { path: "/sites", element: <DeferredSitesPage /> },
          { path: "/settings", element: <DeferredSettingsPage /> },
        ],
      },
    ],
  },
  { path: "*", element: <Navigate to="/dashboard" replace /> },
], {
  // 与 `vite build --base` 保持一致；根路径部署时 import.meta.env.BASE_URL 为 "/"，
  // basename 传 undefined 等价于默认行为。
  basename: import.meta.env.BASE_URL.replace(/\/$/, "") || undefined,
});
