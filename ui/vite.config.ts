import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Built into the Python package and served by the gateway at /ui.
export default defineConfig({
  base: "/ui/",
  plugins: [react()],
  build: { outDir: "../src/promptsmith/ui/dist", emptyOutDir: true },
  // `npm run dev`: the dashboard on :5173 talks to a gateway on :8080.
  server: { proxy: { "/admin": "http://localhost:8080" } },
});
