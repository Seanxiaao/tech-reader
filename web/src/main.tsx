import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { resumePage } from "./place";
import "./styles.css";

resumePage();
createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
