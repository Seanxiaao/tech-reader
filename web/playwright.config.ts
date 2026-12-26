import { existsSync } from "node:fs";
import { defineConfig } from "@playwright/test";

const venv = "../backend/.venv/bin/python";
export default defineConfig({
  testDir: "e2e",
  workers: 1, // the tests share one library
  use: { baseURL: "http://127.0.0.1:8123", viewport: { width: 1200, height: 800 }, trace: "retain-on-failure" },
  webServer: {
    command: `${existsSync(venv) ? venv : "python"} e2e/serve.py 8123`,
    url: "http://127.0.0.1:8123/api/counts",
  },
});
