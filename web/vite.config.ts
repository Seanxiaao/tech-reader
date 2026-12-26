import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: { chunkSizeWarningLimit: 1000 }, // served from the same machine; mostly KaTeX and highlight.js
  // The API checks that Origin matches Host, so the proxy must keep the browser's Host header.
  server: { proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: false } } },
});
