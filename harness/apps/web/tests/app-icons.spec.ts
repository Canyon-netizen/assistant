import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { APP_ICON_VARIANTS, ICON_OUTPUT_DIRECTORY, TILE_SOURCE, renderAppIcons } from '../scripts/render-app-icons.ts'
import { pngSize } from './png-size.ts'

describe('Nexus web install icons', () => {
  it('renders and ships every install icon at its declared size', async () => {
    const icons = await renderAppIcons(await readFile(TILE_SOURCE))
    expect(icons.map(({ variant }) => variant)).toEqual([...APP_ICON_VARIANTS])
    for (const { variant, png } of icons) {
      const size = [variant.size, variant.size]
      expect(pngSize(png)).toEqual(size)
      expect(pngSize(await readFile(join(ICON_OUTPUT_DIRECTORY, variant.file)))).toEqual(size)
    }
  })

  it('rejects non-PNG bytes and incomplete image headers', () => {
    expect(() => pngSize(Buffer.from('<svg/>'))).toThrow(/PNG IHDR/)
    expect(() => pngSize(Buffer.alloc(33))).toThrow(/PNG IHDR/)
  })
})
