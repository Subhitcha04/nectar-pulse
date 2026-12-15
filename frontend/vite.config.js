import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The browser calls /api/*; Vite forwards to the FastAPI container's published port and strips the prefix.
// Same origin for the browser = no CORS configuration to get wrong.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": { target: "http://localhost:8000", rewrite: (p) => p.replace(/^\/api/, "") } } },
});