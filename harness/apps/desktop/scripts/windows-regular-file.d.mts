import type { Buffer } from 'node:buffer'

export function readWindowsRegularFile(path: string, message: string): Promise<Buffer>
