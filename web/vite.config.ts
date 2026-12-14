import { resolve } from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Two builds from one codebase: --mode user (cradlenest.app) and --mode admin (netops.cradlenest.app).
// Each build has its own root, so neither bundle ships the other's pages.
export default defineConfig(({ mode }) => {
  const app = mode === "admin" ? "admin" : "user";
  return {
    root: resolve(__dirname, app),
    publicDir: resolve(__dirname, "public", app),
    plugins: [react()],
    build: { outDir: resolve(__dirname, "dist", app), emptyOutDir: true, sourcemap: false },
    server: { port: app === "admin" ? 5174 : 5173, fs: { allow: [__dirname] } },
    test: {
      root: __dirname,
      include: ["src/**/*.test.{ts,tsx}", "worker/**/*.test.ts"],
      environment: "jsdom",
      setupFiles: ["src/test-setup.ts"],
      exclude: ["**/node_modules/**", "**/._*"], // macOS sidecar files on the exFAT drive
    },
  };
});
