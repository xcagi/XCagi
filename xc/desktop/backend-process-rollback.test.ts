import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const ports = vi.hoisted(() => ({
  userData: '',
  spawn: vi.fn(),
  available: vi.fn(),
  terminate: vi.fn(),
  handoff: vi.fn(),
  pending: vi.fn(),
  rollback: vi.fn(),
  restore: vi.fn(),
  attachBackup: vi.fn(),
}))

vi.mock('electron', () => ({
  app: { isPackaged: false, isQuitting: false, getPath: () => ports.userData, quit: vi.fn() },
  BrowserWindow: { getAllWindows: () => [] },
  dialog: { showMessageBox: vi.fn() },
}))
vi.mock('node:child_process', () => ({ spawn: ports.spawn, execFile: vi.fn(), execFileSync: vi.fn() }))
vi.mock('./desktop-config', () => ({
  APP_NAME: 'XCAGI', DEFAULT_PORT: 17500, DESKTOP_BACKEND_BIND_HOST: '127.0.0.1',
  backendEditionEnv: () => ({}),
  backendExecutable: () => ({ command: 'inert-test-backend', args: ['--desktop'], cwd: ports.userData }),
  isPortAvailable: ports.available,
  isDesktopPackaged: () => false,
  packagedBackendCandidates: () => [], portOccupiedHint: () => '',
  readPackagedProductSku: () => '', repoRoot: () => ports.userData,
}))
vi.mock('./backend-lifecycle', async importOriginal => ({
  ...await importOriginal<typeof import('./backend-lifecycle')>(),
  terminateChildProcess: ports.terminate,
}))
vi.mock('./model-usage-rollback', async importOriginal => ({
  ...await importOriginal<typeof import('./model-usage-rollback')>(),
  handoffModelUsageLedger: ports.handoff,
}))
vi.mock('./rollback', () => ({
  checkPendingRollback: ports.pending, triggerRollback: ports.rollback,
  prepareRollback: vi.fn(), cancelPreparedRollback: vi.fn(),
  attachDatabaseBackupToRollback: ports.attachBackup, clearPreparedRollbackRecoveryRequired: vi.fn(),
  markPreparedRollbackRecoveryRequired: vi.fn(),
}))
vi.mock('./desktop-resilience', () => ({ createForceUpgradeHandler: vi.fn() }))

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

describe('backend stop and rollback writer exclusion', () => {
  let backend: typeof import('./backend-process')
  let child: EventEmitter

  beforeEach(async () => {
    vi.useFakeTimers()
    vi.resetModules()
    ports.userData = fs.mkdtempSync(path.join(os.tmpdir(), 'xcagi-rollback-lifecycle-'))
    ports.available.mockReset().mockResolvedValue(true)
    ports.terminate.mockReset().mockResolvedValue('terminated')
    ports.handoff.mockReset().mockResolvedValue(undefined)
    ports.pending.mockReset().mockReturnValue({ mode: 'windows-full' })
    ports.rollback.mockReset().mockImplementation(async (_reason, beforeRestore) => {
      await beforeRestore()
      ports.restore()
      return { mode: 'windows-full', scheduled: true }
    })
    ports.attachBackup.mockReset()
    const rollback = await import('./rollback.js')
    for (const method of [rollback.markPreparedRollbackRecoveryRequired, rollback.clearPreparedRollbackRecoveryRequired, rollback.cancelPreparedRollback]) vi.mocked(method).mockReset()
    child = Object.assign(new EventEmitter(), {
      stdout: new EventEmitter(), stderr: new EventEmitter(),
      exitCode: null, signalCode: null, kill: vi.fn(),
    })
    ports.spawn.mockReset().mockReturnValue(child)
    backend = await import('./backend-process.js')
  })

  afterEach(() => {
    vi.clearAllTimers()
    vi.useRealTimers()
    fs.rmSync(ports.userData, { recursive: true, force: true })
  })

  it('makes reentrant stop and rollback await the same actual child exit', async () => {
    await backend.startBackend()
    const exit = deferred<string>()
    ports.terminate.mockReturnValue(exit.promise)
    const first = backend.stopBackend()
    const second = backend.stopBackend()
    let stopped = false
    void second.then(() => { stopped = true })
    const rollback = backend.triggerRollbackSafe('test concurrent stop')
    await Promise.resolve()
    await Promise.resolve()

    expect(stopped).toBe(false)
    expect(ports.terminate).toHaveBeenCalledOnce()
    expect(ports.handoff).not.toHaveBeenCalled()
    expect(ports.restore).not.toHaveBeenCalled()
    exit.resolve('terminated')
    await Promise.all([first, second, rollback])
    expect(stopped).toBe(true)
    expect(ports.handoff).toHaveBeenCalledOnce()
    expect(ports.restore).toHaveBeenCalledOnce()
  })

  it('fails the post-update stability window when a renderer crash was recorded', async () => {
    const { desktopRuntime } = await import('./runtime-state.js')
    await backend.startBackend()
    desktopRuntime.mainWindow = { isDestroyed: () => false } as never
    desktopRuntime.rendererFailedDuringStartup = true
    try {
      await expect(backend.waitForPostUpdateStartupStability(1_000)).rejects.toThrow('renderer 进程崩溃')
    } finally {
      desktopRuntime.rendererFailedDuringStartup = false
      desktopRuntime.mainWindow = null
    }
  })

  it('does not spawn after an outstanding port probe resumes during handoff', async () => {
    const available = deferred<boolean>()
    const handoff = deferred<void>()
    ports.available.mockReturnValue(available.promise)
    ports.handoff.mockReturnValue(handoff.promise)
    const starting = backend.startBackend()
    expect(ports.available).toHaveBeenCalledOnce()
    const rollback = backend.triggerRollbackSafe('test outstanding probe')
    await vi.waitFor(() => expect(ports.handoff).toHaveBeenCalledOnce())

    available.resolve(true)
    await starting
    expect(ports.spawn).not.toHaveBeenCalled()
    handoff.resolve(undefined)
    await rollback
  })

  it('invalidates a pending port probe even after an explicit stop has completed', async () => {
    const available = deferred<boolean>()
    ports.available.mockReturnValueOnce(available.promise)
    const starting = backend.startBackend()
    expect(ports.available).toHaveBeenCalledOnce()

    await backend.stopBackend()
    available.resolve(true)
    await starting
    expect(ports.spawn).not.toHaveBeenCalled()

    await backend.startBackend()
    expect(ports.spawn).toHaveBeenCalledOnce()
  })

  it('invalidates a pending start across a completed failed migration preparation', async () => {
    const available = deferred<boolean>()
    ports.available.mockReturnValueOnce(available.promise)
    const starting = backend.startBackend()
    const rollback = await import('./rollback.js')
    vi.mocked(rollback.prepareRollback).mockRejectedValueOnce(new Error('backup unavailable'))
    await expect(backend.runBackendMigrationWithRollback('1.0.0.2')).rejects.toThrow('backup unavailable')

    available.resolve(true)
    await starting
    expect(ports.spawn).not.toHaveBeenCalled()
    await backend.startBackend()
    expect(ports.spawn).toHaveBeenCalledOnce()
  })

  it('does not let stale child errors or exits clear or restart the replacement backend', async () => {
    const { desktopRuntime } = await import('./runtime-state.js')
    const { app } = await import('electron')
    await backend.startBackend()
    await backend.stopBackend()
    const replacement = Object.assign(new EventEmitter(), {
      stdout: new EventEmitter(), stderr: new EventEmitter(),
      exitCode: null, signalCode: null, pid: 123, kill: vi.fn(),
    })
    ports.spawn.mockReturnValueOnce(replacement)
    await backend.startBackend()
    desktopRuntime.verifiedBackendProcess = desktopRuntime.backendProcess
    await vi.advanceTimersByTimeAsync(10_000)
    child.emit('error', new Error('late stop error'))
    child.emit('exit', 1)
    await vi.advanceTimersByTimeAsync(5_000)

    expect(desktopRuntime.backendProcess).toBe(replacement)
    expect(desktopRuntime.verifiedBackendProcess).toBe(replacement)
    expect(desktopRuntime.restartCount).toBe(0)
    expect(app.quit).not.toHaveBeenCalled()
    expect(ports.spawn).toHaveBeenCalledTimes(2)
  })

  it('retains an already spawned backend when a process operation emits error', async () => {
    const { desktopRuntime } = await import('./runtime-state.js')
    const { app } = await import('electron')
    Object.assign(child, { pid: 123 })
    await backend.startBackend()
    desktopRuntime.verifiedBackendProcess = desktopRuntime.backendProcess
    child.emit('error', new Error('kill denied'))
    await backend.startBackend()
    expect(desktopRuntime.backendProcess).toBe(child)
    expect(desktopRuntime.verifiedBackendProcess).toBe(child)
    expect(app.quit).not.toHaveBeenCalled()
    expect(ports.spawn).toHaveBeenCalledOnce()
  })

  it('still clears the current owner and quits when a backend fails to spawn', async () => {
    const { desktopRuntime } = await import('./runtime-state.js')
    const { app } = await import('electron')
    await backend.startBackend()
    child.emit('error', new Error('ENOENT'))
    expect(desktopRuntime.backendProcess).toBeNull()
    expect(app.quit).toHaveBeenCalledOnce()
  })

  it('keeps a scheduled full rollback stopped across queued and direct restarts', async () => {
    await backend.startBackend()
    await vi.advanceTimersByTimeAsync(10_000)
    child.emit('exit', 1) // A normal crash has already queued the 1.5-second restart.
    await expect(backend.triggerRollbackSafe('test scheduled rollback')).resolves.toEqual({
      mode: 'windows-full', scheduled: true,
    })
    await vi.advanceTimersByTimeAsync(5_000)
    await backend.startBackend()
    child.emit('exit', 1) // A late exit notification must not arm another restart.
    await vi.advanceTimersByTimeAsync(5_000)

    expect(ports.spawn).toHaveBeenCalledOnce()
    expect(ports.available).toHaveBeenCalledOnce()
    expect(ports.handoff).toHaveBeenCalledOnce()
  })

  it('retains the live writer and aborts handoff when child termination times out', async () => {
    await backend.startBackend()
    ports.terminate.mockResolvedValue('kill-timeout')
    await expect(backend.triggerRollbackSafe('test stop timeout')).resolves.toBeNull()
    expect(ports.handoff).not.toHaveBeenCalled()
    expect(ports.restore).not.toHaveBeenCalled()
    const { desktopRuntime } = await import('./runtime-state.js')
    expect(desktopRuntime.backendProcess).toBe(child)
  })

  it('still stops the migration owner when a legacy backend owner cannot exit', async () => {
    await backend.startBackend()
    const { desktopRuntime } = await import('./runtime-state.js')
    const migration = Object.assign(new EventEmitter(), { exitCode: null, signalCode: null })
    desktopRuntime.backendMigrationProcess = migration as never
    ports.terminate.mockResolvedValueOnce('kill-timeout').mockResolvedValueOnce('terminated')
    await expect(backend.stopBackend()).rejects.toThrow('后端仍未退出')
    expect(ports.terminate.mock.calls.map(call => call[0])).toEqual([child, migration])
    expect(desktopRuntime.backendProcess).toBe(child)
    expect(desktopRuntime.backendMigrationProcess).toBeNull()
  })

  it.each(['/user-data/data/backup.db', '/user-data/data/备份.db'])('waits for the complete UTF-8 migration backup record %s', async backupPath => {
    const migrating = backend.runBackendMigrationWithRollback('1.0.0.2')
    await vi.waitFor(() => expect(ports.spawn).toHaveBeenCalledOnce())
    const spawned = ports.spawn.mock.results[0].value
    const output = vi.spyOn(process.stdout, 'write').mockReturnValue(true)
    try {
      const record = Buffer.from(`XCAGI_MIGRATION_BACKUP=${backupPath}\n`)
      const split = Buffer.byteLength('XCAGI_MIGRATION_BACKUP=/user-data/data/') + 1
      spawned.stdout.emit('data', record.subarray(0, split))
      expect(ports.attachBackup).not.toHaveBeenCalled()
      spawned.stdout.emit('data', record.subarray(split))
      expect(ports.attachBackup).toHaveBeenCalledExactlyOnceWith(backupPath)
      spawned.exitCode = 0
      spawned.emit('exit', 0)
      spawned.emit('close', 0)
      await migrating
    } finally { output.mockRestore() }
  })

  it('bounds migration diagnostics while retaining the final database error', async () => {
    const migrating = backend.runBackendMigrationWithRollback('1.0.0.2').catch(error => error as Error)
    await vi.waitFor(() => expect(ports.spawn).toHaveBeenCalledOnce())
    const spawned = ports.spawn.mock.results[0].value
    const output = vi.spyOn(process.stderr, 'write').mockReturnValue(true)
    try {
      spawned.stderr.emit('data', Buffer.from(`old diagnostic\n${'中'.repeat(32 * 1024)}\nfinal database error`))
      spawned.exitCode = 1
      spawned.emit('exit', 1)
      spawned.emit('close', 1)
      const failure = await migrating
      expect(failure).toBeInstanceOf(Error)
      expect((failure as Error).message).toContain('final database error')
      expect(Buffer.byteLength((failure as Error).message, 'utf8')).toBeLessThan(66_000)
      expect((failure as Error).message).not.toContain('old diagnostic')
    } finally { output.mockRestore() }
  })

  it('times out a stuck migration only after owned termination finishes', async () => {
    let settled = false
    const migrating = backend.runBackendMigrationWithRollback('1.0.0.2').catch(error => {
      settled = true
      return error as Error
    })
    await vi.waitFor(() => expect(ports.spawn).toHaveBeenCalledOnce())
    const exit = deferred<string>()
    ports.terminate.mockReturnValue(exit.promise)
    await vi.advanceTimersByTimeAsync(180_000)
    expect(ports.terminate).toHaveBeenCalledExactlyOnceWith(child)
    expect(settled).toBe(false)
    await backend.startBackend()
    expect(ports.spawn).toHaveBeenCalledOnce()
    Object.assign(child, { signalCode: 'SIGKILL' })
    child.emit('exit', null, 'SIGKILL')
    child.emit('close', null, 'SIGKILL')
    exit.resolve('killed')
    expect(await migrating).toBeInstanceOf(Error)
    expect(settled).toBe(true)
    const { desktopRuntime } = await import('./runtime-state.js')
    expect(desktopRuntime.backendMigrationProcess).toBeNull()
  })

  it('retains a migration writer after kill timeout and stops it on a later retry', async () => {
    ports.terminate.mockResolvedValue('kill-timeout')
    const migrating = backend.runBackendMigrationWithRollback('1.0.0.2').catch(error => error as Error)
    await vi.waitFor(() => expect(ports.spawn).toHaveBeenCalledOnce())
    await vi.advanceTimersByTimeAsync(180_000)
    const failure = await migrating
    expect(failure).toBeInstanceOf(Error)
    expect((failure as Error).message).toContain('后端仍未退出')
    const { desktopRuntime } = await import('./runtime-state.js')
    expect(desktopRuntime.backendMigrationProcess).toBe(child)
    await backend.startBackend()
    expect(ports.spawn).toHaveBeenCalledOnce()
    Object.assign(child, { exitCode: 1 })
    ports.terminate.mockResolvedValue('already-exited')
    await backend.stopBackend()
    expect(desktopRuntime.backendMigrationProcess).toBeNull()
  })

  it.each(['darwin', 'win32'])('preserves durable %s recovery after an unconfirmed migration timeout', async platformName => {
    const originalPlatform = Object.getOwnPropertyDescriptor(process, 'platform')!
    const rollback = await vi.importActual<typeof import('./rollback')>('./rollback')
    const markerPath = path.join(ports.userData, 'rollback-marker.json')
    const backup = path.join(ports.userData, 'database-before-upgrade.db')
    fs.writeFileSync(backup, 'original customer data')
    fs.writeFileSync(markerPath, JSON.stringify({
      mode: platformName === 'win32' ? 'windows-full' : 'macos-full',
      fromVersion: 'old', toVersion: 'new', backendPath: 'backend', databaseBackupPath: backup,
    }))
    const portsRollback = await import('./rollback.js')
    vi.mocked(portsRollback.markPreparedRollbackRecoveryRequired).mockImplementation(rollback.markPreparedRollbackRecoveryRequired)
    vi.mocked(portsRollback.clearPreparedRollbackRecoveryRequired).mockImplementation(rollback.clearPreparedRollbackRecoveryRequired)
    try {
      Object.defineProperty(process, 'platform', { ...originalPlatform, value: platformName })
      ports.terminate.mockResolvedValue('kill-timeout')
      const migrating = backend.runBackendMigrationWithRollback('1.0.0.2').catch(error => error as Error)
      await vi.waitFor(() => expect(ports.spawn).toHaveBeenCalledOnce())
      expect(rollback.checkPendingRollback()?.recoveryRequired).toBe(true)
      await vi.advanceTimersByTimeAsync(180_000)
      expect(await migrating).toBeInstanceOf(Error)
      rollback.cancelPreparedRollback()
      expect(rollback.checkPendingRollback()?.recoveryRequired).toBe(true)
      expect(fs.readFileSync(backup, 'utf8')).toBe('original customer data')
      const { desktopRuntime } = await import('./runtime-state.js')
      expect(desktopRuntime.backendMigrationProcess).toBe(child)
      await backend.startBackend()
      expect(ports.spawn).toHaveBeenCalledOnce()
    } finally { Object.defineProperty(process, 'platform', originalPlatform) }
  })

  it.each(['', '\n'])('aborts an oversized UTF-8 migration record with terminator %j', async terminator => {
    const migrating = backend.runBackendMigrationWithRollback('1.0.0.2').catch(error => error as Error)
    await vi.waitFor(() => expect(ports.spawn).toHaveBeenCalledOnce())
    const output = vi.spyOn(process.stdout, 'write').mockReturnValue(true)
    try {
      ports.spawn.mock.results[0].value.stdout.emit('data', Buffer.from(`XCAGI_MIGRATION_BACKUP=${'中'.repeat(23000)}${terminator}`))
      const failure = await migrating
      expect((failure as Error).message).toContain('64 KiB')
      expect(ports.attachBackup).not.toHaveBeenCalled()
      expect(ports.terminate).toHaveBeenCalledExactlyOnceWith(child)
    } finally { output.mockRestore() }
  })

  it('leaves real rollback files and the marker intact when ledger handoff fails', async () => {
    const rollback = await vi.importActual<typeof import('./rollback')>('./rollback')
    ports.pending.mockImplementation(rollback.checkPendingRollback)
    ports.rollback.mockImplementation(rollback.triggerRollback)
    const active = path.join(ports.userData, 'active-backend')
    const backup = path.join(ports.userData, 'rollback', 'backend-old')
    fs.mkdirSync(active, { recursive: true })
    fs.mkdirSync(backup, { recursive: true })
    fs.writeFileSync(path.join(active, 'version.txt'), 'new runtime')
    fs.writeFileSync(path.join(backup, 'version.txt'), 'old runtime')
    const marker = path.join(ports.userData, 'rollback-marker.json')
    fs.writeFileSync(marker, JSON.stringify({
      mode: process.platform === 'darwin' ? 'macos-full' : 'backend',
      fromVersion: '1.0.0', toVersion: '1.0.1', preparedAt: '2026-10-29T00:00:00Z',
      backendPath: path.join(active, 'backend'), backupRelPath: 'backend-old',
      appBundlePath: active, appBackupRelPath: 'backend-old',
    }))
    ports.handoff.mockRejectedValue(new Error('pending debit prevents ledger handoff'))

    await expect(backend.triggerRollbackSafe('test pending debit')).resolves.toBeNull()
    expect(ports.handoff).toHaveBeenCalledOnce()
    expect(fs.readFileSync(path.join(active, 'version.txt'), 'utf8')).toBe('new runtime')
    expect(fs.readFileSync(path.join(backup, 'version.txt'), 'utf8')).toBe('old runtime')
    expect(fs.existsSync(marker)).toBe(true)
    expect(fs.existsSync(path.join(ports.userData, 'rollback-applied.json'))).toBe(false)
  })

  it.each(['mods/billing/ledger.json', 'data/ledger.db'])(
    'blocks a Windows owned snapshot from overwriting %s before handoff', async relative => {
      const rollback = await vi.importActual<typeof import('./rollback')>('./rollback')
      const ledger = path.join(ports.userData, relative)
      const active = path.join(ports.userData, 'installation')
      fs.mkdirSync(path.dirname(ledger), { recursive: true })
      fs.mkdirSync(active)
      const json = '{"entries":[],"wallets":{"u":{"balance_units":73}}}'
      const database = Buffer.from('current SQLite bytes must remain untouched')
      fs.writeFileSync(ledger, json)
      fs.writeFileSync(`${ledger}.sqlite3`, database)
      const marker = path.join(ports.userData, 'rollback-marker.json')
      const recovery = JSON.stringify({
        mode: 'windows-full', fromVersion: '1.0.0', toVersion: '1.0.1',
        backendPath: path.join(active, 'backend', 'backend.exe'),
        appPath: path.join(active, 'XCAGI.exe'), appBackupRelPath: 'app-old',
        ownedUserDataRoot: ports.userData,
      })
      fs.writeFileSync(marker, recovery)
      const platform = Object.getOwnPropertyDescriptor(process, 'platform')!
      vi.stubEnv('MODEL_USAGE_LEDGER_PATH', ledger)
      try {
        // Only branch selection changes: real paths/files remain local and no helper is launched.
        Object.defineProperty(process, 'platform', { ...platform, value: 'win32' })
        await expect(rollback.triggerRollback('test owned ledger', ports.handoff))
          .rejects.toThrow(/Mod\/数据库快照/)
      } finally {
        Object.defineProperty(process, 'platform', platform)
        vi.unstubAllEnvs()
      }
      expect(ports.handoff).not.toHaveBeenCalled()
      expect(fs.readFileSync(ledger, 'utf8')).toBe(json)
      expect(fs.readFileSync(`${ledger}.sqlite3`)).toEqual(database)
      expect(fs.readFileSync(marker, 'utf8')).toBe(recovery)
    },
  )
})
