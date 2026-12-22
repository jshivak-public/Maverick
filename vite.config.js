import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Render can briefly route index.html and its assets across two revisions
// during a rolling deploy. Keep executable entry/chunk names stable so a tab
// never points at a hash that disappeared with the previous container.
export default defineConfig({
  plugins: [react()],
  build: {
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        entryFileNames: "assets/app.js",
        chunkFileNames: "assets/[name].js",
        assetFileNames: (assetInfo) => {
          const sourceName = assetInfo.names?.[0] ?? assetInfo.name ?? "asset";
          if (sourceName.endsWith(".css")) {
            return "assets/app.css";
          }
          return "assets/[name]-[hash][extname]";
        },
      },
    },
  },
});
