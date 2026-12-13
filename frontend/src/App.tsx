import { Navigate, Route, Routes } from "react-router";
import { PublicOnlyRoute, RequireAdmin, RequireAuth } from "./auth/guards";
import { AppLayout } from "./components/layout/AppLayout";
import {
  AdminDocumentsPage,
  AdminInvitesPage,
  DocumentsPage,
  KnowledgePage,
  LoginPage,
  SignupPage,
} from "./pages";

export default function App() {
  return (
    <Routes>
      <Route element={<PublicOnlyRoute />}>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/signup" element={<SignupPage />} />
      </Route>
      <Route element={<RequireAuth />}>
        <Route element={<AppLayout />}>
          <Route path="/knowledge" element={<KnowledgePage />} />
          <Route path="/knowledge/:chatId" element={<KnowledgePage />} />
          <Route path="/documents" element={<DocumentsPage />} />
          <Route path="/documents/:chatId" element={<DocumentsPage />} />
          <Route path="/admin" element={<RequireAdmin />}>
            <Route index element={<Navigate to="/admin/documents" replace />} />
            <Route path="documents" element={<AdminDocumentsPage />} />
            <Route path="invites" element={<AdminInvitesPage />} />
          </Route>
        </Route>
      </Route>
      <Route path="/" element={<Navigate to="/knowledge" replace />} />
      <Route path="*" element={<Navigate to="/knowledge" replace />} />
    </Routes>
  );
}
