/** Desktop profile initialization and native recovery. */

import {
  constants,
  fstatSync,
  fsyncSync,
  ftruncateSync,
  lstatSync,
  mkdirSync,
  openSync,
  realpathSync,
  closeSync,
  readFileSync,
  unlinkSync,
  writeFileSync,
  writeSync,
} from 'node:fs'
import { join } from 'node:path'
import { withFileLock } from '@deepseek-ai/dsh-atomic-write'
import {
  DESKTOP_HOST_PACKAGE,
  desktopCorePackageOverrides,
  verifyDesktopCorePackageSet,
} from './core-package-set.ts'
import type { DesktopPaths } from './paths.ts'
import type { DesktopRelease } from './release.ts'
import { readDesktopRuntime } from './runtime-tree.ts'
import { initProfile, readProfileManifest, writeProfileBundles, removeLinkProjections, sanitizeProfile } from '@deepseek-ai/dsh-app-boot'
import { PROFILE_TEMPLATES, type ProfileTemplate } from '@deepseek-ai/dsh-official-bundles'

const PROJECT_NAME = '@deepseek-ai/dsh-desktop-runtime'
const DSH_PACKAGE = '@deepseek-ai/dsh'
const CORE_BUILD_PACKAGE = '@deepseek-ai/dsh-subprocess-local'
const WEB_PROFILE = PROFILE_TEMPLATES.web as ProfileTemplate
const DESKTOP_BUNDLES = [...WEB_PROFILE.bundles, DESKTOP_HOST_PACKAGE]
const WORKSPACE_SETTINGS = 'nodeLinker: hoisted\nautoInstallPeers: false\n'
function writeJson(path: string, value: unknown): void {
  writeFileSync(path, `${JSON.stringify(value, undefined, 2)}\n`, { mode: 0o600 })
}

function workspaceFile(overrides: Readonly<Record<string, string>> = {}): string {
  const entries = Object.entries(overrides).sort(([left], [right]) => left.localeCompare(right))
  const overrideSection = entries.length === 0
    ? ''
    : `overrides:\n${entries.map(([name, spec]) => `  ${JSON.stringify(name)}: ${JSON.stringify(spec)}`).join('\n')}\n`
  if (entries.length === 0) return `packages:\n  - .\n\n${WORKSPACE_SETTINGS}`
  const coreBuildSpec = overrides[CORE_BUILD_PACKAGE]
  const coreBuildKey = coreBuildSpec === undefined
    ? CORE_BUILD_PACKAGE
    : `${CORE_BUILD_PACKAGE}@${coreBuildSpec.replace('file:./', 'file:')}`
  return `packages:\n  - .\n\n${overrideSection}${WORKSPACE_SETTINGS}allowBuilds:\n  node-pty: true\n  koffi: true\n  fs-ext: true\n  ${JSON.stringify(coreBuildKey)}: true\n  '@google/genai': false\n  protobufjs: false\n  node-addon-require-builtin: false\n`
}

function migrateProfileSettings(projectDir: string): void {
  const path = join(projectDir, 'pnpm-workspace.yaml')
  const legacy = `packages:\n  - .\n\n${WORKSPACE_SETTINGS}strictDepBuilds: true\nallowBuilds:\n  node-pty: true\n  koffi: true\n  fs-ext: true\n  "${CORE_BUILD_PACKAGE}": true\n  '@google/genai': false\n  protobufjs: false\n  node-addon-require-builtin: false\n`
  let descriptor: number
  try {
    descriptor = openSync(path, constants.O_RDWR | profileOpenFlags)
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code
    if (code === 'ENOENT' || code === 'ELOOP') return
    // User-owned settings may be read-only. Only generated legacy settings require a write.
    if ((code === 'EACCES' || code === 'EPERM') && !profileSettingsMatch(path, legacy)) return
    throw error
  }
  try {
    if (!matchesProfileSettings(path, descriptor, legacy)) return
    const bytes = Buffer.from(workspaceFile())
    for (let offset = 0; offset < bytes.length;) {
      const count = writeSync(descriptor, bytes, offset, bytes.length - offset, offset)
      if (count === 0) throw new Error('desktop project: could not replace workspace settings')
      offset += count
    }
    ftruncateSync(descriptor, bytes.length)
  } finally {
    closeSync(descriptor)
  }
}

const profileOpenFlags = constants.O_NOFOLLOW | constants.O_NONBLOCK

function profileSettingsMatch(path: string, expected: string): boolean {
  const descriptor = openSync(path, constants.O_RDONLY | profileOpenFlags)
  try {
    return matchesProfileSettings(path, descriptor, expected)
  } finally {
    closeSync(descriptor)
  }
}

function matchesProfileSettings(path: string, descriptor: number, expected: string): boolean {
  return matchesRegularEntry(path, descriptor) && readFileSync(descriptor, 'utf8').replaceAll('\r\n', '\n') === expected
}

function matchesRegularEntry(path: string, descriptor: number): boolean {
  const info = fstatSync(descriptor, { bigint: true })
  const entry = lstatSync(path, { bigint: true, throwIfNoEntry: false })
  return info.isFile() && entry?.isFile() === true && info.dev === entry.dev && info.ino === entry.ino
}

function acquireProfileLock(path: string): number {
  return openSync(path, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL, 0o600)
}

function replaceExitedProfileLock(path: string): number {
  let existing: number
  try {
    existing = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code
    if (code === 'ENOENT') return acquireProfileLock(path)
    if (code === 'ELOOP' || code === 'EISDIR') throw new Error('desktop project: profile lock is not a regular file', { cause: error })
    throw error
  }
  try {
    if (!matchesRegularEntry(path, existing)) throw new Error('desktop project: profile lock is not a regular file')
    const owner = Number.parseInt(readFileSync(existing, 'utf8').trim(), 10)
    let active = !Number.isSafeInteger(owner) || owner <= 0
    if (!active) {
      try {
        process.kill(owner, 0)
        active = true
      } catch (error) {
        active = (error as NodeJS.ErrnoException).code !== 'ESRCH'
      }
    }
    if (active) throw new Error('desktop project: another profile operation is active')
    if (!matchesRegularEntry(path, existing)) throw new Error('desktop project: profile lock changed during recovery')
    unlinkSync(path)
    return acquireProfileLock(path)
  } finally {
    closeSync(existing)
  }
}

/** Initializes the Desktop profile and disables third-party bundles during recovery. */
export class DesktopProjectManager {
  /**
   * @param paths - Electron-owned package state and reserved desktop profile paths.
   * @param runtime - location of the bundled application runtime.
   */
  constructor(
    readonly paths: DesktopPaths,
    readonly runtime: { readonly dsh: string },
  ) {}

  /**
   * Back up the profile patch and disable third-party bundles without loading application resources.
   * The caller must stop the Host first.
   * @returns Backup path after the locked profile write, or undefined if the patch was absent.
   */
  async disableAllPlugins(): Promise<string | undefined> {
    return this.withLock(() => sanitizeProfile('dsh', this.paths.profile, DESKTOP_BUNDLES))
  }

  /**
   * Load application metadata and prepare the external plugin profile without installing packages.
   */
  async applyRelease(): Promise<void> {
    await this.withLock(() => {
      // Validation only: an unreadable or mismatched runtime descriptor stops preparation before the Host starts.
      readDesktopRuntime(this.runtime.dsh)
      migrateProfileSettings(this.paths.profile)
      createPluginProfile(this.paths.profile)
      removeLinkProjections(this.paths.profile)
    })
  }

  private async withLock<T>(operation: () => T | Promise<T>): Promise<T> {
    mkdirSync(this.paths.profile, { recursive: true, mode: 0o700 })
    const lockPath = join(realpathSync(this.paths.profile), 'lock')
    let descriptor: number
    try {
      descriptor = acquireProfileLock(lockPath)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
      // Serialize stale-lock recovery while retaining the existing lock path for all profile writers.
      descriptor = await withFileLock(`${lockPath}.recovery`, () => Promise.resolve(replaceExitedProfileLock(lockPath)))
    }
    try {
      writeSync(descriptor, `${String(process.pid)}\n`)
      fsyncSync(descriptor)
      return await operation()
    } finally {
      try {
        if (!matchesRegularEntry(lockPath, descriptor)) throw new Error('desktop project: profile lock changed before release')
        unlinkSync(lockPath)
      } finally {
        closeSync(descriptor)
      }
    }
  }
}

/** Create build-only project metadata for materializing the signed runtime. */
export function createRuntimeProjectMetadata(projectDir: string, release: DesktopRelease): void {
  mkdirSync(projectDir, { recursive: true, mode: 0o700 })
  const packageSet = verifyDesktopCorePackageSet(projectDir, release.version)
  const manifest = {
    name: PROJECT_NAME,
    private: true,
    version: '0.0.0',
    dependencies: desktopCorePackageOverrides(packageSet),
    dsh: { profile: { bundles: [...DESKTOP_BUNDLES] } },
  }
  writeJson(join(projectDir, 'package.json'), manifest)
  writeFileSync(
    join(projectDir, 'pnpm-workspace.yaml'),
    workspaceFile(desktopCorePackageOverrides(packageSet)),
    { mode: 0o600 },
  )
}

/**
 * Create metadata for the unpackaged development project that links the current workspace.
 * @param projectDir - Disposable development profile directory.
 * @param release - Release identity shared by the linked CLI package and Electron shell.
 */
export function createDevelopmentProjectMetadata(projectDir: string, release: DesktopRelease): void {
  mkdirSync(projectDir, { recursive: true, mode: 0o700 })
  const manifest = {
    name: PROJECT_NAME,
    private: true,
    version: '0.0.0',
    dependencies: {
      [DSH_PACKAGE]: release.version,
      [DESKTOP_HOST_PACKAGE]: release.version,
    },
    dsh: { profile: { bundles: [...DESKTOP_BUNDLES] } },
  }
  writeJson(join(projectDir, 'package.json'), manifest)
  writeFileSync(join(projectDir, 'pnpm-workspace.yaml'), workspaceFile(), { mode: 0o600 })
}

/** Initialize the desktop profile and retain its private bundle in existing compositions. */
export function createPluginProfile(projectDir: string): void {
  initProfile(projectDir, DESKTOP_BUNDLES)
  const manifest = readProfileManifest('dsh', projectDir)
  const bundles = manifest.dsh?.profile?.bundles ?? []
  if (bundles.includes(DESKTOP_HOST_PACKAGE)) return
  const hostIndex = bundles.findLastIndex(name => WEB_PROFILE.bundles.includes(name)) + 1
  writeProfileBundles(projectDir, manifest, [
    ...bundles.slice(0, hostIndex), DESKTOP_HOST_PACKAGE, ...bundles.slice(hostIndex),
  ])
}
