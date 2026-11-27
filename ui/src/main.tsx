import "@fontsource/instrument-sans/400.css";
import "@fontsource/instrument-sans/500.css";
import "@fontsource/instrument-sans/600.css";
import "@fontsource/instrument-serif/400.css";
import "@fontsource/geist-mono/400.css";
import "@fontsource/geist-mono/500.css";
import "./styles.css";

import { StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { api, keyStore, setSessionKey } from "./api";
import { Shell } from "./components/Shell";
import { ToastProvider } from "./lib/hooks";
import { AgentPage } from "./pages/Agent";
import { Home } from "./pages/Home";
import { NewAgent } from "./pages/NewAgent";
import { SignIn } from "./pages/SignIn";
import { ConnectPage } from "./pages/tabs/Connect";

function App() {
  const navigate = useNavigate();
  const [key, setKey] = useState<string | null>(keyStore.get());
  const [checked, setChecked] = useState(false);

  const signOut = useCallback(() => {
    keyStore.clear();
    setSessionKey(null);
    setKey(null);
    navigate("/signin", { replace: true });
  }, [navigate]);

  useEffect(() => {
    setSessionKey(key, signOut);
    if (!key) { setChecked(true); return; }
    api.session(key).then(() => setChecked(true)).catch(() => { signOut(); setChecked(true); });
  }, [key, signOut]);

  if (!checked) return null;

  if (!key) {
    return (
      <Routes>
        <Route path="*" element={<SignIn onSignedIn={(k) => {
          keyStore.set(k);
          setSessionKey(k, signOut); // before the first render of the signed-in app, whose children fetch immediately
          setKey(k);
          navigate("/", { replace: true });
        }} />} />
      </Routes>
    );
  }
  return (
    <Routes>
      <Route path="/signin" element={<Navigate to="/" replace />} />
      <Route element={<Shell onSignOut={signOut} />}>
        <Route index element={<Home />} />
        <Route path="new" element={<NewAgent />} />
        <Route path="connect" element={<ConnectPage />} />
        <Route path="agents/:agentId/*" element={<AgentPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter basename="/ui">
      <ToastProvider>
        <App />
      </ToastProvider>
    </BrowserRouter>
  </StrictMode>,
);
