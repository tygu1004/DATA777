import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  optimizeDeps: {
    exclude: ["@rerun-io/web-viewer"],
  },
  build: {
    target: "esnext",
    outDir: "../src/data777/webdist",
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/api": "http://localhost:8777",
    },
  },
});
