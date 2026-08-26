import { HashRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider, useAuth } from './auth/AuthContext.jsx';
import { ToastProvider } from './components/Toast.jsx';
import { PharmacyDataProvider } from './hooks/usePharmacyData.jsx';
import { SearchProvider } from './hooks/useSearchQuery.jsx';
import { AlertDrawerProvider } from './hooks/useAlertDrawer.jsx';
import Layout from './components/Layout.jsx';
import Login from './pages/Login.jsx';
import Overview from './pages/Overview.jsx';
import Alerts from './pages/Alerts.jsx';
import MatchedBatches from './pages/MatchedBatches.jsx';
import Inventory from './pages/Inventory.jsx';
import Import from './pages/Import.jsx';
import Reports from './pages/Reports.jsx';
import Accuracy from './pages/Accuracy.jsx';
import BatchLookup from './pages/BatchLookup.jsx';
import ComplianceLedger from './pages/ComplianceLedger.jsx';
import HowItWorks from './pages/HowItWorks.jsx';
import Settings from './pages/Settings.jsx';

function Gate({ children }) {
  const { me, loading } = useAuth();
  if (loading) return null;
  if (!me) return <Login />;
  return children;
}

export default function App() {
  return (
    <HashRouter>
      <AuthProvider>
        <ToastProvider>
          <Gate>
            <PharmacyDataProvider>
              <SearchProvider>
                <AlertDrawerProvider>
                  <Routes>
                    <Route element={<Layout />}>
                      <Route path="/" element={<Overview />} />
                      <Route path="/alerts" element={<Alerts />} />
                      <Route path="/matched" element={<MatchedBatches />} />
                      <Route path="/inventory" element={<Inventory />} />
                      <Route path="/import" element={<Import />} />
                      <Route path="/reports" element={<Reports />} />
                      <Route path="/accuracy" element={<Accuracy />} />
                      <Route path="/lookup" element={<BatchLookup />} />
                      <Route path="/ledger" element={<ComplianceLedger />} />
                      <Route path="/how" element={<HowItWorks />} />
                      <Route path="/settings" element={<Settings />} />
                      <Route path="*" element={<Navigate to="/" replace />} />
                    </Route>
                  </Routes>
                </AlertDrawerProvider>
              </SearchProvider>
            </PharmacyDataProvider>
          </Gate>
        </ToastProvider>
      </AuthProvider>
    </HashRouter>
  );
}
