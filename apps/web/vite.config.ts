import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const BUILD_ID = new Date()
  .toISOString()
  .replace(/[^0-9]/g, "")
  .slice(0, 14);

export default defineConfig({
  plugins: [react()],
  define: { __BUILD_ID__: JSON.stringify(BUILD_ID) },
  server: {
    // `npm start -- --hmr`: the Worker (API, emulated D1 and R2) runs on 8787.
    proxy: { "/api": "http://127.0.0.1:8787" },
  },
  build: {
    target: "es2022",
    sourcemap: false,
    rollupOptions: {
      input: { main: "index.html", sw: "src/sw.ts" },
      output: {
        // The service worker must live at /sw.js (its scope is its own directory).
        entryFileNames: (chunk) => (chunk.name === "sw" ? "sw.js" : "assets/[name]-[hash].js"),
      },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./test/setup.ts"],
    include: ["test/**/*.test.{ts,tsx}"],
  },
});
