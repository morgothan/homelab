import { fileRoutes } from "filesystem-routing/vite";
import solid from "@solidjs/vite-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  // Mount path for the built client. Docker passes READER_BASE; local dev and
  // tests use "/" so links stay root-relative.
  base: process.env.VITE_BASE || "/",
  plugins: [
    solid({ start: true, extensions: [".jsx", ".tsx"], diagnostics: true }),
    fileRoutes({ types: true }),
  ],
  test: { environment: "jsdom" },
});
