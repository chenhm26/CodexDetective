import React from "react";
import { createRoot } from "react-dom/client";
import Framework7 from "framework7/lite";
import Toggle from "framework7/components/toggle";
import Framework7React, { App as Framework7App } from "framework7-react";
import "framework7/css";
import "framework7/components/toggle/css";
import { App } from "./App.jsx";
import { initialAppearance, darkMode } from "./Controls.jsx";
import "./styles.css";
import "./subscription.css";
import "./monitor.css";

Framework7.use([Framework7React, Toggle]);

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <Framework7App name="Codex 侦探姬" theme="ios" darkMode={darkMode(initialAppearance)}
      colors={{ primary: "#007aff" }}>
      <App />
    </Framework7App>
  </React.StrictMode>,
);
