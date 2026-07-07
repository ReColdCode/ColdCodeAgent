import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const devPort = Number(env.VITE_DEV_PORT || env.VITE_PORT || 15173);
  const devHost = env.VITE_DEV_HOST || "127.0.0.1";

  return {
    plugins: [react()],
    server: {
      host: devHost,
      port: devPort,
      strictPort: true,
      hmr: {
        host: devHost,
        port: devPort,
      },
    },
    preview: {
      host: devHost,
    },
  };
});
