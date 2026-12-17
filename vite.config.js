import { defineConfig } from "vite";

const apiHost = process.env.HOST || "127.0.0.1";
const apiPort = process.env.PORT || "8000";

export default defineConfig({
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: `http://${apiHost}:${apiPort}`,
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
