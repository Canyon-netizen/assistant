import { defineConfig } from 'tsdown'

/**
 * Node-only host bridge. The `./shared` subpath (route constants and wire types
 * for the browser package) resolves the tsc-emitted tree directly.
 */
export default defineConfig([
  {
    entry: ['lib/types/index.js'],
    outDir: 'lib',
    format: ['esm'],
    platform: 'node',
    target: 'es2024',
    fixedExtension: false,
    dts: false,
    clean: false,
  },
])
