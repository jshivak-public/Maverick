import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import AppErrorBoundary from "./AppErrorBoundary.jsx";
import DemoAccessGate from "./DemoAccessGate.jsx";
import "./styles.css";

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <AppErrorBoundary>
      <DemoAccessGate><App /></DemoAccessGate>
    </AppErrorBoundary>
  </React.StrictMode>,
);
