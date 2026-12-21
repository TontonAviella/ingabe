import { cogProtocol } from '@geomatico/maplibre-cog-protocol';
import maplibregl from 'maplibre-gl';
import { Protocol } from 'pmtiles';
import { lazy, Suspense, useEffect, useState } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { AppSidebar } from '@/components/app-sidebar';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { IndustryGate } from '@/components/IndustryGate';
import { hasMapRail } from '@/components/MapDrawer';
import { SidebarProvider } from '@/components/ui/sidebar';
import { Toaster } from '@/components/ui/sonner';
import { ProjectsProvider } from './contexts/ProjectsContext';
import './App.css';
import { OptionalAuth, Provider, RequireAuth } from '@mundi/ee';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Lazy-loaded route components — each gets its own chunk
const MapsList = lazy(() => import('./components/MapsList'));
const ProjectView = lazy(() => import('./components/ProjectView'));
const OrganizationMembers = lazy(() => import('./pages/OrganizationMembers'));
const Companies = lazy(() => import('./pages/Companies'));
const NotFound = lazy(() => import('./pages/NotFound'));
const RequestAccess = lazy(() => import('./pages/RequestAccess'));
const SignIn = lazy(() => import('./pages/SignIn'));
const PrivacyPolicy = lazy(() => import('./pages/PrivacyPolicy'));
const TermsOfService = lazy(() => import('./pages/TermsOfService'));

function RouteLoader() {
  return (
    <div className="flex items-center justify-center min-h-[50vh]">
      <div className="animate-spin h-8 w-8 border-4 border-primary border-t-transparent rounded-full" />
    </div>
  );
}

/** The app's own rail: a map has one of its own, with the way home at its top, and two side by side said the same twice. */
function AppRail() {
  const { pathname } = useLocation();
  return hasMapRail(pathname) ? null : <AppSidebar />;
}

function AppContent() {
  useEffect(() => {
    const protocol = new Protocol();
    maplibregl.addProtocol('pmtiles', protocol.tile);
    maplibregl.addProtocol('cog', cogProtocol);
    return () => {
      maplibregl.removeProtocol('pmtiles');
      maplibregl.removeProtocol('cog');
    };
  }, []);

  return (
    <BrowserRouter>
      <SidebarProvider className="z-50">
        <ProjectsProvider>
          <AppRail />

          <IndustryGate />
          <ErrorBoundary>
            <Suspense fallback={<RouteLoader />}>
              <Routes>
                <Route
                  path="/"
                  element={
                    <RequireAuth>
                      <MapsList />
                    </RequireAuth>
                  }
                />
                <Route
                  path="/project/:projectId/:versionIdParam?"
                  element={
                    <OptionalAuth>
                      <ProjectView />
                    </OptionalAuth>
                  }
                />
                <Route
                  path="/admin/companies"
                  element={
                    <RequireAuth>
                      <Companies />
                    </RequireAuth>
                  }
                />
                <Route
                  path="/settings/organization"
                  element={
                    <RequireAuth>
                      <OrganizationMembers />
                    </RequireAuth>
                  }
                />
                {/* Ingabe is invite-only: a sign-up becomes a request (src/services/access_requests.py). */}
                <Route path="/sign-up" element={<Navigate to="/request-access" replace />} />
                <Route path="/request-access" element={<RequestAccess />} />
                {/* Before WorkOS' page: codes go only to invited addresses (src/routes/auth_routes.py). */}
                <Route path="/sign-in" element={<SignIn />} />
                <Route path="/privacy" element={<PrivacyPolicy />} />
                <Route path="/terms" element={<TermsOfService />} />
                <Route path="*" element={<NotFound />} />
              </Routes>
            </Suspense>
          </ErrorBoundary>
        </ProjectsProvider>
      </SidebarProvider>
    </BrowserRouter>
  );
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 3,
      retryDelay: (attempt) => Math.min(1000 * 2 ** attempt, 15000),
      staleTime: 30_000, // 30s — data stays fresh for 30s before background refetch
      gcTime: 5 * 60_000, // 5min — unused cache entries garbage-collected after 5min
      networkMode: 'online', // pause queries when browser goes offline
    },
    mutations: {
      retry: 1,
      networkMode: 'online',
    },
  },
});

function OfflineBanner() {
  const [isOffline, setIsOffline] = useState(!navigator.onLine);
  useEffect(() => {
    const goOffline = () => setIsOffline(true);
    const goOnline = () => setIsOffline(false);
    window.addEventListener('offline', goOffline);
    window.addEventListener('online', goOnline);
    return () => {
      window.removeEventListener('offline', goOffline);
      window.removeEventListener('online', goOnline);
    };
  }, []);
  if (!isOffline) return null;
  return (
    <div className="pointer-events-none fixed top-0 left-0 right-0 z-[9999] bg-destructive text-canvas text-center py-2 text-sm font-medium">
      You are offline. Some features may be unavailable.
    </div>
  );
}

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <Provider>
        <OfflineBanner />
        <AppContent />
        {/* at the top: at the bottom of a map it lies on the question box */}
        <Toaster position="top-center" />
      </Provider>
    </QueryClientProvider>
  );
}

export default App;
