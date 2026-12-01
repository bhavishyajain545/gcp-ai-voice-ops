import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Built output lands in ../voice/static, which the FastAPI app serves (index.html at /, hashed assets under /assets).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: { outDir: "../voice/static", emptyOutDir: true, sourcemap: false, chunkSizeWarningLimit: 700 },
  server: {
    port: 5173,
    proxy: Object.fromEntries(["/api", "/login", "/logout", "/auth", "/health", "/ws"].map((p) => [p, { target: "http://localhost:8090", changeOrigin: true, ws: true }])),
  },
});
