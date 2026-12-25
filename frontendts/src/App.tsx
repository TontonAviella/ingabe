import { cogProtocol } from '@geomatico/maplibre-cog-protocol';
import maplibregl from 'maplibre-gl';
import { Protocol } from 'pmtiles';
import { Suspense, useEffect } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { IndustryGate, YourIndustry } from '@/components/IndustryGate';
import { hasMapRail } from '@/components/MapDrawer';
import { HomeLink, RAIL } from '@/components/Rail';
import { TroubleBox } from '@/components/Trouble';
import { Toaster } from '@/components/ui/sonner';
import { ProjectsProvider } from './contexts/ProjectsContext';
import { useOffline } from './hooks/useOffline';
import { lazyPage } from './lib/lazyPage';
import { useNewVersion } from './lib/newVersion';
import { askAgain, askAgainIn } from './lib/serverAway';
import './App.css';
import { AccountMenu, OptionalAuth, OrgSwitcher, Provider, RequireAuth, useIsSignedOut } from '@mundi/ee';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Lazy-loaded route components — each gets its own chunk
const MapsList = lazyPage(() => import('./components/MapsList'));
const ProjectView = lazyPage(() => import('./components/ProjectView'));
const OrganizationMembers = lazyPage(() => import('./pages/OrganizationMembers'));
const Companies = lazyPage(() => import('./pages/Companies'));
const Sharing = lazyPage(() => import('./pages/Sharing'));
const NotFound = lazyPage(() => import('./pages/NotFound'));
const RequestAccess = lazyPage(() => import('./pages/RequestAccess'));
const SignIn = lazyPage(() => import('./pages/SignIn'));
const PrivacyPolicy = lazyPage(() => import('./pages/PrivacyPolicy'));
const TermsOfService = lazyPage(() => import('./pages/TermsOfService'));

function RouteLoader() {
  return (
    <div className="flex items-center justify-center min-h-[50vh]">
      <div className="animate-spin h-8 w-8 border-4 border-primary border-t-transparent rounded-full" />
    </div>
  );
}

/** The rail of every page but a map, whose own holds its tools (MapDrawer): the way home, and at its foot who you are.
 * Nobody signed in, nothing to open: no rail. */
function AppRail({ here }: { here: string }) {
  if (useIsSignedOut()) return null;
  return (
    <nav aria-label="Ingabe" className={`${RAIL} sticky z-40 max-lg:bottom-0 lg:top-0 lg:h-screen`}>
      <HomeLink here={here === '/'} />
      <div className="contents lg:mt-auto lg:flex lg:flex-col lg:gap-1">
        <OrgSwitcher />
        <AccountMenu>
          <YourIndustry />
        </AccountMenu>
      </div>
    </nav>
  );
}

/** A page beside its rail; on phones and upright tablets above it. Without a connection the page says so at its top; a
 * map says it itself, under the farm's name (MapLibreMap). */
function Page({ children }: React.PropsWithChildren) {
  const { pathname } = useLocation();
  useNewVersion(pathname.split('/').slice(0, 3).join('/')); // a map's versions are one place
  const own = hasMapRail(pathname);
  const offline = useOffline() && !own;
  return (
    <div className={`flex min-h-svh w-full ${own ? '' : 'max-lg:flex-col-reverse'}`}>
      {own ? null : <AppRail here={pathname} />}
      <main className={`flex min-w-0 grow ${offline ? 'flex-wrap content-start' : ''}`}>
        {offline && (
          <div className="w-full p-3 pb-0">
            <TroubleBox>No connection. This page may be out of date until it returns.</TroubleBox>
          </div>
        )}
        {children}
      </main>
    </div>
  );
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
      <ProjectsProvider>
        <Page>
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
                  path="/admin/sharing"
                  element={
                    <RequireAuth>
                      <Sharing />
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
        </Page>
      </ProjectsProvider>
    </BrowserRouter>
  );
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: askAgain, // a server that is away is asked until it answers
      retryDelay: askAgainIn,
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

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <Provider>
        <AppContent />
        {/* at the top: at the bottom of a map it lies on the question box */}
        {/* under the name of the map, which stands at the top */}
        <Toaster position="top-center" offset={{ top: 76 }} mobileOffset={{ top: 84 }} />
      </Provider>
    </QueryClientProvider>
  );
}

export default App;
