import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "./styles/tokens.css";
import "./styles/app.css";
import "./styles/map.css";
import "./styles/shell.css";
import "./styles/phone.css";
import "./styles/calm.css";
import "./styles/sign-in.css";
import { App } from "./App";
import { AuthGate } from "./components/AuthGate";
import { detectInitialLocale, setActiveLocale } from "./i18n";
import { applyTheme, readStoredTheme } from "./lib/theme";

setActiveLocale(detectInitialLocale(), { persist: false });
applyTheme(readStoredTheme());

const rootElement = document.getElementById("root");
if (rootElement === null) {
  throw new Error("Root mount container 'root' not found");
}

createRoot(rootElement).render(
  <StrictMode>
    <AuthGate>
      <App startView="today" />
    </AuthGate>
  </StrictMode>,
);
