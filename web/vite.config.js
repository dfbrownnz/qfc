import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The API serves the built app at /app. In development, "npm run dev" passes data requests to the API.
export default defineConfig({
  base: "/app/",
  plugins: [react()],
  server: { host: "127.0.0.1", proxy: { "/review": "http://127.0.0.1:3000" } },
});
