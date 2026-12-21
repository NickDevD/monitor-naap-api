import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// O FastAPI serve o build em /static e devolve index.html para as rotas da SPA.
// Em desenvolvimento (npm run dev) a SPA fica na raiz e as chamadas /api vão para o backend local.
export default defineConfig(({ command }) => ({
  plugins: [react()],
  base: command === "build" ? "/static/" : "/",
  build: {
    outDir: "dist",
    assetsDir: "assets",
    assetsInlineLimit: 0,
    emptyOutDir: true,
    rolldownOptions: {
      output: {
        // Cada tela já sai em arquivo próprio (React.lazy em App.jsx). O React fica num arquivo separado,
        // que quase nunca muda: o navegador reaproveita o cache dele entre atualizações do sistema.
        codeSplitting: { groups: [{ name: "react", test: /node_modules[\\/](react|react-dom|scheduler)[\\/]/ }] },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8010",
        changeOrigin: true,
        // O backend confere a origem das escritas; o proxy se apresenta como o próprio backend.
        configure: (proxy) => proxy.on("proxyReq", (request) => {
          if (request.getHeader("origin")) request.setHeader("origin", "http://127.0.0.1:8010");
        }),
      },
    },
  },
}));
