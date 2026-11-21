import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The window is transparent and frameless; no assets needed at build time.
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: {
    port: 5173,
    strictPort: true,
  },
  envPrefix: ["VITE_", "TAURI_"],
  build: {
    target: "es2021",
    minify: "esbuild",
    outDir: "dist",
  },
});
