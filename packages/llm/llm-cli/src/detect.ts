import { accessSync, constants } from 'node:fs'
import path from 'node:path'

export interface CliProviderSnapshot {
  readonly id: string
  readonly displayName: string
  readonly installed: boolean
  readonly binary?: string | undefined
  readonly ready: boolean
  readonly accountSummary?: string | undefined
  readonly modelsCount: number
  readonly defaultModel: string
  readonly note?: string | undefined
}

function isExecutable(filePath: string): boolean {
  try {
    accessSync(filePath, constants.X_OK)
    return true
  } catch {
    return false
  }
}

/**
 * Locate an executable CLI binary across explicit config, environment override,
 * standard Homebrew/local paths, and `PATH`.
 */
export function findCliBinary(
  preferred: string,
  envVar: string,
  names: readonly string[],
): string | undefined {
  const candidates: string[] = []
  if (preferred.trim().length > 0) candidates.push(preferred.trim())
  const envVal = process.env[envVar]?.trim()
  if (envVal) candidates.push(envVal)

  for (const name of names) {
    candidates.push(`/opt/homebrew/bin/${name}`)
    candidates.push(`/usr/local/bin/${name}`)
  }

  const pathDirs = (process.env.PATH ?? '').split(path.delimiter).filter(Boolean)
  for (const dir of pathDirs) {
    for (const name of names) {
      candidates.push(path.join(dir, name))
    }
  }

  for (const candidate of candidates) {
    if (isExecutable(candidate)) return candidate
  }
  return undefined
}

/**
 * Ensure loopback hosts bypass any ambient HTTP proxy while preserving external
 * proxy settings for upstream OAuth/API calls.
 */
export function appendLoopbackNoProxy(existing: string | undefined): string {
  const parts = (existing ?? '')
    .split(',')
    .map(item => item.trim())
    .filter(Boolean)
  for (const host of ['127.0.0.1', 'localhost', '::1']) {
    if (!parts.includes(host)) parts.push(host)
  }
  return parts.join(',')
}
