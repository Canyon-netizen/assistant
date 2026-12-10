import { describe, expect, it } from 'vitest'
import { parse } from '../vendor/element/src/index.ts'

describe('Cordis Element tokenization', () => {
  it('keeps nested tags, attributes, and interpolations in source order', () => {
    const elements = parse('<message enabled><b>Hello {name}</b><br/>Goodbye</message>', { name: 'Lee' })
    expect(elements.map(String).join('')).toBe('<message enabled><b>Hello Lee</b><br/>Goodbye</message>')
  })

  it('strips comments with normal and HTML-compatible endings', () => {
    const elements = parse('<message>first<!-- remark --><!-- second --!><b>note</b></message>')
    expect(elements.map(String).join('')).toBe('<message>first<b>note</b></message>')
  })

  it('retains text adjacent to angled and curly delimiters', () => {
    expect(parse('  left {name}\nright  ', { name: 'Lee' }).map(String).join('')).toBe('  left Lee\nright  ')
    expect(parse('See {guide} and <b>notes</b>.').map(String).join('')).toBe('See {guide} and <b>notes</b>.')
  })
})
