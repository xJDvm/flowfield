import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

/** Vite configuration for the canvas client; the dev server proxies `/ws` to the backend. */
export default defineConfig({
  root: fileURLToPath(new URL(".", import.meta.url)),
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/ws": {
        target: "ws://127.0.0.1:8765",
        ws: true,
      },
    },
  },
});
