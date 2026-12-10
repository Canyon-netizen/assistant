import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { expect, it } from 'vitest'
import { chromium } from 'playwright'
import { APP_ICON_VARIANTS } from '../scripts/render-app-icons.ts'

const DIST_ROOT = fileURLToPath(new URL('../dist', import.meta.url))

it('ships Nexus browser and install metadata', async () => {
  const index = await readFile(join(DIST_ROOT, 'index.html'), 'utf8')
  expect(index).toContain('<title>Nexus · Research Workspace</title>')
  expect(index).toContain('<link rel="manifest" href="./manifest.webmanifest" />')
  expect(index).toContain('<link rel="apple-touch-icon" href="./apple-touch-icon.png" />')
  expect(index).toContain('<meta name="apple-mobile-web-app-title" content="Nexus" />')
  for (const [file, scheme] of [['favicon.svg', 'light'], ['favicon-dark.svg', 'dark']] as const) {
    expect(index).toContain('href="./' + file + '" media="(prefers-color-scheme: ' + scheme + ')"')
    expect(await readFile(join(DIST_ROOT, file), 'utf8')).toContain('id="nx-star"')
  }
  const manifest: unknown = JSON.parse(await readFile(join(DIST_ROOT, 'manifest.webmanifest'), 'utf8'))
  expect(manifest).toEqual({
    name: 'Nexus · Research Workspace',
    short_name: 'Nexus',
    start_url: './',
    scope: './',
    display: 'standalone',
    background_color: '#0b1120',
    theme_color: '#0b1120',
    icons: [
      { src: 'icon-192.png', sizes: '192x192', type: 'image/png', purpose: 'any' },
      { src: 'icon-512.png', sizes: '512x512', type: 'image/png', purpose: 'any' },
      { src: 'icon-maskable-512.png', sizes: '512x512', type: 'image/png', purpose: 'maskable' },
    ],
  })
})

it('decodes every Nexus install icon and keeps an opaque maskable background', async () => {
  const browser = await chromium.launch({ headless: true })
  try {
    const page = await browser.newPage()
    for (const { file, size } of APP_ICON_VARIANTS) {
      const bytes = await readFile(join(DIST_ROOT, file))
      const asset = await page.evaluate(async (url) => {
        const image = new Image()
        image.src = url
        await image.decode()
        const canvas = document.createElement('canvas')
        canvas.width = image.naturalWidth
        canvas.height = image.naturalHeight
        const context = canvas.getContext('2d')!
        context.drawImage(image, 0, 0)
        const corner = [...context.getImageData(0, 0, 1, 1).data]
        const center = [...context.getImageData(canvas.width / 2, canvas.height / 2, 1, 1).data]
        const { width, height } = canvas
        const data = context.getImageData(0, 0, width, height).data
        let markRadius = 0
        for (let pixel = 0; pixel < width * height; pixel += 1) {
          const offset = pixel * 4
          if (data[offset]! + data[offset + 1]! + data[offset + 2]! <= 420) continue
          markRadius = Math.max(markRadius, Math.hypot(pixel % width - width / 2, Math.floor(pixel / width) - height / 2))
        }
        return { size: [width, height], corner, center, markRadius }
      }, 'data:image/png;base64,' + bytes.toString('base64'))
      expect(asset.size, file).toEqual([size, size])
      expect(asset.corner, file).toEqual([11, 17, 32, 255])
      expect(asset.center, file).not.toEqual(asset.corner)
      if (file === 'icon-maskable-512.png') {
        expect(asset.markRadius).toBeGreaterThan(size * 0.25)
        expect(asset.markRadius).toBeLessThanOrEqual(size * 0.4)
      }
    }
  } finally { await browser.close() }
})
