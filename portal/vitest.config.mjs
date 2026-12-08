// Vitest config: unit tests for the portal's pure logic in lib/*.test.ts (P&L, changes, sign-off, loading).
// Run: npm test. The tests read the engine's published April files from public/data/ through Node's fs.
import { defineConfig } from "vitest/config";
import { fileURLToPath } from "node:url";

export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL(".", import.meta.url)) } },
  test: { include: ["lib/**/*.test.ts"], environment: "node" },
});
