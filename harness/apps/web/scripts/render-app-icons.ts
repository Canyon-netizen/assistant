/** Render the committed Web install icons from the Nexus favicon. */
import { readFile, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const TILE_SOURCE = fileURLToPath(new URL('../public/favicon.svg', import.meta.url))
export const ICON_OUTPUT_DIRECTORY = fileURLToPath(new URL('../public/', import.meta.url))

export const APP_ICON_VARIANTS = [
  { file: 'icon-192.png', size: 192 },
  { file: 'icon-512.png', size: 512 },
  { file: 'icon-maskable-512.png', size: 512 },
  { file: 'apple-touch-icon.png', size: 180 },
] as const

/**
 * Render the square launcher tiles. The opaque background covers the
 * platform mask and the Nexus star lies within its central safe area.
 */
export async function renderAppIcons(source: Buffer) {
  const { default: sharp } = await import('sharp')
  return Promise.all(APP_ICON_VARIANTS.map(async variant => ({
    variant,
    png: await sharp(source)
      .resize(variant.size, variant.size)
      .flatten({ background: '#0b1120' })
      .png()
      .toBuffer(),
  })))
}

async function main(): Promise<void> {
  const icons = await renderAppIcons(await readFile(TILE_SOURCE))
  await Promise.all(icons.map(({ variant, png }) => writeFile(resolve(ICON_OUTPUT_DIRECTORY, variant.file), png)))
  console.info('Rendered Nexus install icons.')
}

if (process.argv[1] !== undefined && import.meta.filename === resolve(process.argv[1])) await main()
