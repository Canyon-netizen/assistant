import { EventEmitter } from 'node:events'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { NexusBackendSupervisor } from '../src/backend-supervisor.ts'

const io = vi.hoisted(() => ({ request: vi.fn(), spawn: vi.fn() }))
vi.mock('node:http', () => ({ default: { request: io.request } }))
vi.mock('node:child_process', () => ({ spawn: io.spawn }))
vi.mock('../src/mcp-bridge.ts', () => ({
  buildCleanBackendEnv: () => ({}),
  resolveAssistantDataDir: () => '/fixture/nexus-data',
  resolveAssistantRepo: () => undefined,
  resolveBundledBackendBinary: () => '/fixture/Nexus',
}))

class FakeChild extends EventEmitter {
  readonly pid = 20
  exitCode: number | null = null
  signalCode: string | null = null

  crash(): void {
    this.exitCode = 1
    this.emit('exit', this.exitCode, null)
  }

  kill(signal: string): void {
    this.signalCode = signal
    this.emit('exit', null, signal)
  }
}

const url = new URL('http://127.0.0.1:7860')
let listener: 'nexus' | 'foreign' | 'vacant'
let child: FakeChild
let supervisor: NexusBackendSupervisor

beforeEach(() => {
  vi.useFakeTimers()
  listener = 'vacant'
  io.request.mockImplementation((_options, onResponse) => {
    const request = new EventEmitter()
    return Object.assign(request, {
      destroy: () => undefined,
      end: () => {
        if (listener === 'vacant') {
          request.emit('error', Object.assign(new Error('refused'), { code: 'ECONNREFUSED' }))
          return
        }
        const response = Object.assign(new EventEmitter(), { statusCode: 200, setEncoding: vi.fn() })
        onResponse(response)
        response.emit('data', listener === 'nexus' ? '{"service":"Nexus Research API","mode":"api-only"}' : '{}')
        response.emit('end')
      },
    })
  })
  io.spawn.mockImplementation(() => {
    listener = 'nexus'
    child = new FakeChild()
    return child
  })
  supervisor = new NexusBackendSupervisor(url, '', true)
})

afterEach(async () => {
  await supervisor.dispose()
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('Nexus backend recovery', () => {
  it('leaves a port occupied by a different service alone', async () => {
    listener = 'foreign'
    expect((await supervisor.ensureStarted()).mode).toBe('occupied')
    expect((await supervisor.restart()).mode).toBe('occupied')
    expect(io.spawn).not.toHaveBeenCalled()
  })

  it('leaves an existing Nexus backend under its original ownership', async () => {
    listener = 'nexus'
    expect(await supervisor.restart()).toMatchObject({ mode: 'reused', managedBySupervisor: false })
    expect(io.spawn).not.toHaveBeenCalled()
  })

  it('recovers an owned backend with backoff and stops recovery on disposal', async () => {
    await expect(supervisor.ensureStarted()).resolves.toMatchObject({ mode: 'spawned' })
    expect(io.spawn).toHaveBeenCalledOnce()
    listener = 'vacant'
    child.crash()
    expect(supervisor.getStatus().mode).toBe('recovering')
    await vi.advanceTimersByTimeAsync(999)
    expect(io.spawn).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(1)
    expect(io.spawn).toHaveBeenCalledTimes(2)
    expect(supervisor.getStatus().mode).toBe('spawned')
    listener = 'vacant'
    child.crash()
    await supervisor.dispose()
    await vi.advanceTimersByTimeAsync(2500)
    expect(io.spawn).toHaveBeenCalledTimes(2)
  })
})
