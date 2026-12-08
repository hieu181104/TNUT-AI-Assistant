import { Navigate, Route, Routes } from 'react-router-dom';
import AdminLayout from './components/AdminLayout';
import { useAuth } from './context/AuthContext';
import AdminLoginPage from './pages/AdminLoginPage';
import ChatPage from './pages/ChatPage';
import DashboardPage from './pages/admin/DashboardPage';
import DocumentsPage from './pages/admin/DocumentsPage';
import PublicationPage from './pages/admin/PublicationPage';
import WebReviewPage from './pages/admin/WebReviewPage';
import FeedbackPage from './pages/admin/FeedbackPage';
import UnansweredPage from './pages/admin/UnansweredPage';
import { LoadingState } from './components/UI';

function ProtectedRoute({ children }: { children: JSX.Element }) {
  const { user, loading } = useAuth();
  if (loading) return <LoadingState label="Đang xác thực phiên quản trị..." />;
  if (!user) return <Navigate to="/admin/login" replace />;
  return children;
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/chat" replace />} />
      <Route path="/chat" element={<ChatPage />} />
      <Route path="/admin/login" element={<AdminLoginPage />} />
      <Route path="/admin" element={<ProtectedRoute><AdminLayout /></ProtectedRoute>}>
        <Route path="dashboard" element={<DashboardPage />} />
        <Route path="documents" element={<DocumentsPage />} />
        <Route path="web-review" element={<WebReviewPage />} />
        <Route path="publication" element={<PublicationPage />} />
        <Route path="feedback" element={<FeedbackPage />} />
        <Route path="unanswered" element={<UnansweredPage />} />
        <Route index element={<Navigate to="dashboard" replace />} />
      </Route>
      <Route path="*" element={<Navigate to="/chat" replace />} />
    </Routes>
  );
}
