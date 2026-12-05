import { BrowserWindow, app, dialog } from 'electron'
import { execFile, spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { StringDecoder } from 'node:string_decoder'
import backendLog from 'electron-log/node'
import {
  APP_NAME,
  DEFAULT_PORT,
  DESKTOP_BACKEND_BIND_HOST,
  backendEditionEnv,
  backendExecutable,
  isPortAvailable,
  isDesktopPackaged,
  packagedBackendCandidates,
  portOccupiedHint,
  readPackagedProductSku,
  repoRoot,
} from './desktop-config'
import { desktopRuntime, hasVerifiedDesktopBackend, isLiveDesktopBackend } from './runtime-state'
import {
  attachDatabaseBackupToRollback,
  cancelPreparedRollback,
  checkPendingRollback,
  clearPreparedRollbackRecoveryRequired,
  markPreparedRollbackRecoveryRequired,
  prepareRollback,
  triggerRollback,
  type RollbackTriggerResult,
} from './rollback'
import { relayBackendOutput, terminateChildProcess, waitForChildExit } from './backend-lifecycle'
import { desktopBackendChallenge, desktopBackendEnv } from './backend-env'
import { sanitizeBackendProxyEnv } from './backend-env-utils'
import { createForceUpgradeHandler } from './desktop-resilience'
import { loopbackHttpGet } from './backend-loopback-http'
import { clearBackendStopRequest, markBackendStopRequested, shouldRestartBackendAfterExit } from './backend-process-stop-guard'
import { handoffModelUsageLedger } from './model-usage-rollback'

export const POST_UPDATE_STABILITY_MS = 5_000
let backendRestartTimer: NodeJS.Timeout | null = null
let migrationStopInProgress = false
let rollbackAttempt: Promise<RollbackTriggerResult | null> | null = null
let backendStopAttempt: Promise<void> | null = null
// Invalidate an in-flight start even when stop completes before its port probe.
let backendStartGeneration = 0

// The upstream file transport rotates during use and closes each synchronous write;
// no process-lifetime stream, unbounded async queue, or competing log writer remains.
// electron-log 5.4.4 caches NullFile after an initial I/O failure. Own its registry
// and evict only failed entries so the next write can retry after disk recovery.
// These two upstream internal APIs are pinned and covered by first-access fault tests.
type LogRegistryFile = { path: string; isNull(): boolean }
type LogRegistry = { store: Record<string, LogRegistryFile>; provide(options: unknown): LogRegistryFile }
const FileRegistry = require('electron-log/src/node/transports/file/FileRegistry.js') as new () => LogRegistry
const registry = new FileRegistry()
const provideLogFile = registry.provide.bind(registry)
registry.provide = options => {
  const file = provideLogFile(options)
  if (file.isNull()) delete registry.store[file.path]
  return file
}
const fileTransport = require('electron-log/src/node/transports/file/index.js') as (
  logger: typeof backendLog, dependencies: Record<string, unknown>,
) => typeof backendLog.transports.file
const logDependencies = (backendLog as typeof backendLog & { dependencies: Record<string, unknown> }).dependencies
backendLog.transports.file = fileTransport(backendLog, { ...logDependencies, registry })
backendLog.transports.file.setAppName(APP_NAME)
backendLog.transports.file.resolvePathFn = () => path.join(app.getPath('userData'), 'logs', 'electron-backend.log')
backendLog.transports.file.maxSize = 8 * 1024 * 1024
backendLog.transports.file.sync = true
backendLog.transports.file.format = '{text}'
backendLog.transports.console.level = false
backendLog.transports.remote.level = false
// Internal file/rotation errors still use this console writer when its normal transport is disabled.
backendLog.transports.console.writeFn = ({ message }) => console.error('[xcagi-desktop] backend log unavailable', ...message.data)
const BACKEND_LOG_MAX_CHARACTERS = 16_384

export function writeBackendLog(line: string): void {
  try {
    backendLog.info(line.length > BACKEND_LOG_MAX_CHARACTERS
      ? `${line.slice(0, BACKEND_LOG_MAX_CHARACTERS)}\n[backend-log truncated ${line.length - BACKEND_LOG_MAX_CHARACTERS} characters]`
      : line.trimEnd())
  } catch (error) {
    console.error('[xcagi-desktop] backend log unavailable', error)
  }
}

export const checkForceUpgrade = createForceUpgradeHandler({
  appName: APP_NAME,
  writeLog: writeBackendLog,
  beforeInstall: runBackendMigrationWithRollback,
  onInstallFailed: cancelPreparedRollback,
  prepareQuit: stopBackend,
})

export function packagedBackendHealthTimeoutMs(): number {
  if (!isDesktopPackaged()) {
    return 60_000
  }
  // 首次启动：Alembic、Mod 种子、太阳鸟花名册等可能超过 60s
  return process.platform === 'win32' ? 180_000 : 120_000
}

/** 轻量就绪探测：/api/ping 无 NeuroBus 载荷，轮询更快。 */
export async function waitForBackendPing(
  port: number,
  timeoutMs = packagedBackendHealthTimeoutMs()
): Promise<void> {
  const started = Date.now()
  while (Date.now() - started <= timeoutMs) {
    if (await probeBackendPing(port, 2_000)) return
    await new Promise(resolve => setTimeout(resolve, 150))
  }
  const airplayHint =
    port === 5000
      ? ' 5000 是历史开发端口，正式桌面版默认端口为 17500；请清理 XCAGI_DESKTOP_PORT 后重启。'
      : ''
  const firstBootHint = isDesktopPackaged()
    ? ' 若仍失败，请查看数据目录 logs/ 下后端日志，或从菜单导出诊断包。'
    : ''
  throw new Error(
    `后端 /api/ping 在 ${timeoutMs}ms 内未就绪（端口 ${port}）。${airplayHint}${firstBootHint}`
  )
}

/** @deprecated 使用 waitForBackendPing；保留别名供测试/旧引用。 */
export const waitForBackendHealth = waitForBackendPing

const HEALTH_WATCH_INTERVAL_MS = 20_000
const HEALTH_FAILURES_BEFORE_RESTART = 3
const HEALTH_RESTART_BUDGET = 3
let healthWatchdogTimer: NodeJS.Timeout | null = null
let healthFailures = 0
let healthEverReady = false
let healthCheckInFlight = false
let healthWatchdogGeneration = 0
let healthRestarts = 0
let healthHealthySince: number | null = null
let healthLastReadyAt: number | null = null

/** 把后端健康状态推给渲染端；渲染端据此恢复请求，而不是刷新整个页面。 */
let backendHealthNotifier: ((state: 'unhealthy' | 'restarting' | 'ready') => void) | null = null

export function setBackendHealthNotifier(
  notifier: ((state: 'unhealthy' | 'restarting' | 'ready') => void) | null
): void {
  backendHealthNotifier = notifier
}

function broadcastBackendHealth(state: 'unhealthy' | 'restarting' | 'ready'): void {
  try {
    backendHealthNotifier?.(state)
  } catch {
    /* 通知失败不影响重启流程 */
  }
}

async function probeBackendPing(port = DEFAULT_PORT, timeoutMs = 3_000): Promise<boolean> {
  const owner = desktopRuntime.backendProcess
  try {
    if (isLiveDesktopBackend(owner)) {
      const challenge = desktopBackendChallenge()
      const response = await loopbackHttpGet(`http://127.0.0.1:${port}/api/ping?desktop_challenge=${challenge.nonce}`, timeoutMs)
      if (response.ok && response.getHeader('server').toLowerCase().includes('uvicorn')
        && challenge.verify(response.getHeader('x-xcagi-desktop-proof'))
        && desktopRuntime.backendProcess === owner && isLiveDesktopBackend(owner)) {
        desktopRuntime.verifiedBackendProcess = owner
        desktopRuntime.startupMarks.backendHealthMs ??= Date.now() - (desktopRuntime.startupMarks.backendSpawnMs ?? Date.now())
        return true
      }
    }
  } catch { /* A missing or unproven listener never establishes ownership. */ }
  if (desktopRuntime.verifiedBackendProcess === owner) desktopRuntime.verifiedBackendProcess = null
  return false
}

function recordBackendHealthy(): void {
  const now = Date.now()
  // Suspend/clock changes do not prove continuously healthy operation.
  if (healthLastReadyAt === null || now < healthLastReadyAt
    || now - healthLastReadyAt > HEALTH_WATCH_INTERVAL_MS * 2) healthHealthySince = now
  healthHealthySince ??= now
  healthLastReadyAt = now
  if (now - healthHealthySince >= BACKEND_STABLE_WINDOW_MS) healthRestarts = 0
  healthFailures = 0
  healthEverReady = true
}

async function runHealthCheck(generation: number): Promise<void> {
  const active = () => generation === healthWatchdogGeneration && healthWatchdogTimer !== null
    && !app.isQuitting && !migrationStopInProgress
  if (!active() || healthCheckInFlight || backendStopAttempt) return
  const owner = desktopRuntime.backendProcess
  if (!isLiveDesktopBackend(owner)) return
  healthCheckInFlight = true
  try {
    const wasVerified = hasVerifiedDesktopBackend()
    const healthy = await probeBackendPing()
    // The probe yielded: stop/quit/rollback or another child may now own the lifecycle.
    if (!active() || backendStopAttempt || desktopRuntime.backendProcess !== owner || !isLiveDesktopBackend(owner)) return
    if (healthy) {
      recordBackendHealthy()
      if (!wasVerified) broadcastBackendHealth('ready')
      return
    }
    healthHealthySince = healthLastReadyAt = null
    // 首次就绪前不判定失联，避免把冷启动阶段的探测失败当成故障。
    if (!healthEverReady) return
    healthFailures += 1
    writeBackendLog(`[health] backend ping failed ${healthFailures}/${HEALTH_FAILURES_BEFORE_RESTART}\n`)
    if (healthFailures < HEALTH_FAILURES_BEFORE_RESTART) return
    if (healthRestarts >= HEALTH_RESTART_BUDGET) {
      writeBackendLog('[health] backend unresponsive; restart budget exhausted\n')
      broadcastBackendHealth('unhealthy')
      return
    }
    healthRestarts += 1
    healthFailures = 0
    broadcastBackendHealth('restarting')
    writeBackendLog('[health] backend unresponsive; restarting in place\n')
    await stopBackend()
    if (!active()) return
    await startBackend()
    if (!active()) return
    const replacement = desktopRuntime.backendProcess
    const ready = await waitForBackendPing(DEFAULT_PORT, 90_000).then(() => true).catch(() => false)
    if (!active() || desktopRuntime.backendProcess !== replacement) return
    if (ready) {
      recordBackendHealthy()
      writeBackendLog('[health] backend recovered after restart\n')
      broadcastBackendHealth('ready')
    } else {
      writeBackendLog('[health] backend still unresponsive after restart\n')
      broadcastBackendHealth('unhealthy')
    }
  } catch (error) {
    if (active()) {
      writeBackendLog(`[health] restart failed: ${error instanceof Error ? error.message : String(error)}\n`)
      broadcastBackendHealth('unhealthy')
    }
  } finally {
    if (generation === healthWatchdogGeneration) healthCheckInFlight = false
  }
}

/** 常驻健康看门狗：进程还在但接口失联时原地重启，不通过刷新页面掩盖问题。 */
export function startBackendHealthWatchdog(): void {
  if (healthWatchdogTimer || app.isQuitting) return
  const generation = ++healthWatchdogGeneration
  healthWatchdogTimer = setInterval(() => { void runHealthCheck(generation) }, HEALTH_WATCH_INTERVAL_MS)
  healthWatchdogTimer.unref?.()
}

export function stopBackendHealthWatchdog(): void {
  healthWatchdogGeneration += 1
  if (healthWatchdogTimer) clearInterval(healthWatchdogTimer)
  healthWatchdogTimer = null
  healthFailures = 0
  healthEverReady = false
  healthCheckInFlight = false
  healthRestarts = 0
  healthHealthySince = healthLastReadyAt = null
}

const STARTUP_HEALTH_LIMIT_MS = 180_000

/** 同一进程内轮询 /api/health，直到 healthy 或超过启动时限。不改写 health 返回值。 */
async function waitForStartupHealth(port: number, timeoutMs: number): Promise<boolean> {
  const budget = Math.min(Math.max(timeoutMs, 0), STARTUP_HEALTH_LIMIT_MS)
  const started = Date.now()
  let last = ''
  while (Date.now() - started <= budget) {
    try {
      const response = await loopbackHttpGet(`http://127.0.0.1:${port}/api/health`, 2_000)
      if (response.ok) {
        const body = (await response.json()) as {
          status?: string
          degradedReasons?: string[]
        }
        const status = String(body.status || '')
        const reasons = Array.isArray(body.degradedReasons) ? body.degradedReasons.join(',') : ''
        const line = `${status}|${reasons}`
        if (line !== last) {
          console.log(`[xcagi-desktop] startup health status=${status} reasons=${reasons || '-'}`)
          last = line
        }
        if (status === 'healthy') {
          return true
        }
      }
    } catch {
      /* health route still coming up */
    }
    await new Promise(resolve => setTimeout(resolve, 500))
  }
  console.warn(
    `[xcagi-desktop] startup health stayed non-healthy for ${budget}ms last=${last || 'none'}`
  )
  return false
}

/** ping 就绪且业务路由已挂载（fast-start deferred 完成后）再加载主应用。 */
export async function waitForBackendApplicationReady(
  port: number,
  timeoutMs = packagedBackendHealthTimeoutMs(),
  options?: { skipPing?: boolean }
): Promise<void> {
  if (!options?.skipPing) {
    await waitForBackendPing(port, timeoutMs)
  }
  const started = Date.now()
  const remaining = () => Math.max(0, timeoutMs - (Date.now() - started))
  while (remaining() > 0) {
    try {
      const response = await loopbackHttpGet(`http://127.0.0.1:${port}/api/desktop/status`, 2_000)
      if (response.ok) {
        const body = (await response.json()) as {
          appRoutesReady?: boolean
          readyForUi?: boolean
        }
        const routesReady = body.appRoutesReady === true || body.readyForUi === true
        if (routesReady) {
          await waitForStartupHealth(port, remaining())
          return
        }
      }
    } catch {
      /* routes still registering */
    }
    await new Promise(resolve => setTimeout(resolve, 150))
  }
  console.warn('[xcagi-desktop] appRoutesReady 未在时限内为 true，仍加载主应用')
}

/** 分阶段就绪：TCP 后即可出窗；desktop/status 软等待，不阻塞 60s 全量 Mod。 */
export async function waitForBackendStatus(port: number, timeoutMs = 60_000): Promise<Record<string, unknown> | null> {
  const started = Date.now()
  while (Date.now() - started <= timeoutMs) {
    try {
      const response = await loopbackHttpGet(`http://127.0.0.1:${port}/api/desktop/status`, 2_000)
      if (response.ok) {
        desktopRuntime.startupMarks.desktopStatusMs = Date.now() - (desktopRuntime.startupMarks.backendSpawnMs ?? started)
        return (await response.json()) as Record<string, unknown>
      }
    } catch {
      /* backend still importing routers */
    }
    await new Promise(resolve => setTimeout(resolve, 400))
  }
  console.warn(`[xcagi-desktop] /api/desktop/status 未在 ${timeoutMs}ms 内就绪，仍加载前端`)
  return null
}

/**
 * 检查启动自检 + 自动恢复状态，必要时弹窗提示用户。
 *
 * 后端启动时 recover_if_corrupt 会检测主库：
 * - action=ok：库健康，不弹
 * - action=restored：库损坏但已从备份恢复，弹警告（数据可能回退到上次备份）
 * - action=corrupt_no_backup：库损坏且无可用备份，弹错误（严重，可能丢失数据）
 */
export async function showDbRecoveryDialogIfNeeded(status: Record<string, unknown> | null): Promise<void> {
  if (!status) return
  const recovery = status.dbRecovery as { action?: string; detail?: string | null } | undefined
  if (!recovery || recovery.action === 'ok') return

  if (recovery.action === 'corrupt_no_backup') {
    await dialog.showMessageBox({
      type: 'error',
      title: APP_NAME,
      message: '数据库损坏且无可用备份',
      detail:
        'XCAGI 启动时检测到数据库损坏，但未找到可用的备份文件。\n\n' +
        '应用仍会启动，但可能无法访问历史数据。请从菜单「导出诊断包」收集日志后联系技术支持。\n' +
        '建议尽快从外部备份（如 USB 备份）恢复 data/xcagi.db。'
    })
    return
  }

  if (recovery.action === 'restored') {
    const fromBackup = recovery.detail || '未知备份'
    await dialog.showMessageBox({
      type: 'warning',
      title: APP_NAME,
      message: '数据库已从备份自动恢复',
      detail:
        `XCAGI 启动时检测到数据库损坏，已自动从备份恢复：${fromBackup}\n\n` +
        '最近一次备份之后产生的数据可能丢失。请检查关键业务数据是否完整。\n' +
        '如需手动恢复更早的备份，请从菜单「打开数据目录」找到 backups/ 文件夹。'
    })
  }
}

/**
 * 连续快速重启的稳定窗口：后端**健康运行**超过该时长即视为已恢复，
 * 自动拉起计数复位，使上限只约束「连续崩溃」而不是终身累计。
 */
export const BACKEND_STABLE_WINDOW_MS = 60_000

/**
 * 启动前等待端口释放。上一个实例可能刚收到退出信号但尚未完成 socket 关闭，
 * 单次预检会把这段正常收尾误判成“端口被占用”。
 */
async function waitForPortAvailable(port: number, timeoutMs = 5_000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() <= deadline) {
    if (await isPortAvailable(port)) {
      return true
    }
    await new Promise(resolve => setTimeout(resolve, 250))
  }
  return false
}

export async function startBackend(): Promise<void> {
  if (migrationStopInProgress || backendStopAttempt || desktopRuntime.backendMigrationProcess || app.isQuitting) return
  if (desktopRuntime.backendProcess) {
    return
  }

  const executable = backendExecutable()
  if (isDesktopPackaged() && !fs.existsSync(executable.command)) {
    const candidates = packagedBackendCandidates().map(candidate => `- ${candidate}`).join('\n')
    const detail =
      `找不到后端程序：${executable.command}\n\n` +
      `已检查：\n${candidates}\n\n` +
      `请确认安装包包含 resources/backend/${process.platform === 'win32' ? 'xcagi-backend.exe' : 'xcagi-backend'}。`
    writeBackendLog(`[error] ${detail}\n`)
    showBackendErrorBox('找不到后端程序', detail)
    return
  }

  // 桌面模式不做端口避让：启动前预检 DEFAULT_PORT，被占则直接引导用户，避免后端
  // 启动后立即退出再触发无意义的自动重启。先等待数秒，给上一实例的收尾让路。
  const generation = backendStartGeneration
  const portFree = await waitForPortAvailable(DEFAULT_PORT)
  // A completed stop or migration also invalidates this earlier start intent.
  if (generation !== backendStartGeneration || migrationStopInProgress || backendStopAttempt || desktopRuntime.backendMigrationProcess || app.isQuitting || desktopRuntime.backendProcess) return
  if (!portFree) {
    const hint = portOccupiedHint(DEFAULT_PORT)
    writeBackendLog(`[error] port ${DEFAULT_PORT} occupied after retry, abort backend spawn\n`)
    showBackendErrorBox(`端口 ${DEFAULT_PORT} 已被占用`, hint)
    return
  }

  desktopRuntime.startupMarks.backendSpawnMs = Date.now()
  // 清掉上一轮的健康耗时，避免用陈旧值误判「已稳定运行」。
  desktopRuntime.startupMarks.backendHealthMs = undefined
  writeBackendLog(`[bootstrap] ${JSON.stringify({
    platform: process.platform, arch: process.arch, packaged: isDesktopPackaged(),
    resourcesPath: isDesktopPackaged() ? process.resourcesPath : null,
    userData: app.getPath('userData'), sku: readPackagedProductSku() || 'generic',
  })}\n`)
  writeBackendLog(`[spawn] ${executable.command} ${executable.args.join(' ')}\n`)
  writeBackendLog(`[cwd] ${executable.cwd}\n`)
  desktopRuntime.verifiedBackendProcess = null
  // Keep the watchdog armed once a backend has ever been verified. Clearing
  // this bit on recovery starts permanently disables retries when the new
  // process stays alive but never answers ping. The cold-start default and
  // stopBackendHealthWatchdog() still reset it at the proper lifecycle boundary.
  healthFailures = 0
  healthHealthySince = healthLastReadyAt = null
  const child = spawn(executable.command, executable.args, {
    cwd: executable.cwd,
    env: desktopBackendEnv({
      ...sanitizeBackendProxyEnv(process.env),
      XCAGI_DESKTOP_MODE: '1',
      XCAGI_DATA_DIR: app.getPath('userData'),
      XCAGI_API_HOST: DESKTOP_BACKEND_BIND_HOST,
      XCAGI_UVICORN_RELOAD: '0',
      XCAGI_GLOBAL_RATE_LIMIT: '0',
      // 必须小于前端 40s 流停滞看门狗：后端先返回确定性超时事件，
      // 避免前端先判定「连接中断、状态未确认」。
      XCAGI_CHAT_STREAM_FIRST_TOKEN_TIMEOUT_SEC:
        process.env.XCAGI_CHAT_STREAM_FIRST_TOKEN_TIMEOUT_SEC || '35',
      LOG_LEVEL: process.env.LOG_LEVEL || (isDesktopPackaged() ? 'WARNING' : 'INFO'),
      XCAGI_DESKTOP_FAST_START: '1',
      // 后端父进程看门狗：Electron 崩溃/被强杀时后端自行退出，避免残留进程占住端口。
      XCAGI_PARENT_PID: String(process.pid),
      ...backendEditionEnv(),
      PYTHONUTF8: '1'
    }, isDesktopPackaged() ? undefined : repoRoot(), isDesktopPackaged() ? process.resourcesPath : undefined),
    windowsHide: true
  })
  desktopRuntime.backendProcess = child
  child.stdout.on('data', data => relayBackendOutput('stdout', data, isDesktopPackaged(), writeBackendLog))
  child.stderr.on('data', data => relayBackendOutput('stderr', data, isDesktopPackaged(), writeBackendLog))
  child.on('error', error => {
    // A delayed event from an old owner cannot clear a replacement or quit it.
    if (desktopRuntime.backendProcess !== child) {
      writeBackendLog(`[error] ignoring stale backend error: ${error.message}\n`)
      return
    }
    // Node also emits 'error' when a spawned process cannot be killed. Retain
    // ownership until its actual exit; never allow another writer on that signal.
    if (typeof child.pid === 'number' && child.pid > 0) {
      writeBackendLog(`[error] owned backend process error: ${error.message}\n`)
      return
    }
    if (desktopRuntime.verifiedBackendProcess === child) desktopRuntime.verifiedBackendProcess = null
    handleBackendSpawnError(error)
  })
  child.on('exit', code => {
    if (desktopRuntime.verifiedBackendProcess === child) desktopRuntime.verifiedBackendProcess = null
    if (desktopRuntime.backendProcess !== child) {
      writeBackendLog(`[exit] stale or intentionally stopped backend exited code=${code}\n`)
      return
    }
    const uptimeMs = Date.now() - (desktopRuntime.startupMarks.backendSpawnMs ?? Date.now())
    writeBackendLog(`[exit] backend process exited code=${code} uptime=${uptimeMs}ms\n`)
    if (desktopRuntime.backendProcess === child) desktopRuntime.backendProcess = null
    if (!shouldRestartBackendAfterExit(child, app.isQuitting === true, migrationStopInProgress === true)) {
      return
    }
    // 通知自治控制器 backend 退出（控制器据此追踪崩溃频率，5min ≥3 次则自动回滚）
    desktopRuntime.autonomyController?.ingest({
      source: 'backend_exit',
      kind: 'backend_exit',
      severity: 'crit',
      detail: `backend exited code=${code} uptime=${uptimeMs}ms`,
      ts: Date.now(),
      payload: { code, uptimeMs, restartCount: desktopRuntime.restartCount },
    })
    // 快速退出（< 5 秒）：通常是端口占用或配置错误，不自动重启以免浪费用户时间
    if (uptimeMs < 5000) {
      showBackendErrorBox(
        '后端服务启动后立即退出',
        `后端服务启动后立即退出（code=${code}）。\n\n请查看数据目录 logs/ 下后端日志，或从菜单导出诊断包。`
      )
      return
    }
    // 上一轮后端已稳定运行超过窗口 → 视为已恢复，复位「连续重启」计数，
    // 否则 restartCount 会终身累计，历史上崩过 3 次后便永久放弃自动拉起。
    if (backendWasStable(uptimeMs)) {
      desktopRuntime.restartCount = 0
    }
    desktopRuntime.restartCount += 1
    if (desktopRuntime.restartCount <= 3) {
      if (backendRestartTimer) clearTimeout(backendRestartTimer)
      backendRestartTimer = setTimeout(() => {
        backendRestartTimer = null
        if (!migrationStopInProgress) void startBackend()
      }, 1500)
      return
    }
    showBackendErrorBox('后端服务已退出', `后端服务已退出（code=${code}），请重启 XCAGI。`)
  })
}

export async function runBackendMigrationWithRollback(toVersion: string): Promise<void> {
  if (migrationStopInProgress || desktopRuntime.backendMigrationProcess) throw new Error('数据库迁移仍在进行，不能再次启动迁移。')
  const fullRollback = process.platform === 'win32' || process.platform === 'darwin'
  const platformName = process.platform === 'win32' ? 'Windows' : 'macOS'
  const resumeBackendAfterPrepareFailure = desktopRuntime.backendProcess !== null || backendRestartTimer !== null
  backendStartGeneration += 1
  migrationStopInProgress = true
  if (resumeBackendAfterPrepareFailure) {
    if (backendRestartTimer) { clearTimeout(backendRestartTimer); backendRestartTimer = null }
    try { await stopBackend() } catch (error) { migrationStopInProgress = false; throw error }
  }
  let prepared = false
  let migrationStarted = false
  try {
    await prepareRollback(toVersion)
    prepared = true
    if (fullRollback) markPreparedRollbackRecoveryRequired()
    migrationStarted = true
    await runBackendMigration()
    if (fullRollback) clearPreparedRollbackRecoveryRequired()
  } catch (error) {
    if (fullRollback && prepared) {
      if (!migrationStarted) {
        writeBackendLog(`[rollback] ${platformName} 数据迁移尚未启动：无法持久化恢复意图，因此未启动迁移子进程。恢复快照保留。\n`)
      } else {
        writeBackendLog(`[rollback] ${platformName} 数据迁移失败，迁移前持久化的恢复意图仍有效；保留完整恢复记录。\n`)
      }
      app.quit()
      migrationStopInProgress = false
      throw new Error(migrationStarted
        ? `${platformName} 后端迁移失败，已保留迁移前持久化的恢复记录并安排下次启动恢复：${error instanceof Error ? error.message : String(error)}`
        : `${platformName} 后端迁移未启动，恢复意图无法持久化；未启动迁移子进程。恢复快照已保留：${error instanceof Error ? error.message : String(error)}`)
    }
    migrationStopInProgress = false
    if (!prepared && resumeBackendAfterPrepareFailure) {
      try { await startBackend() } catch (restartError) { writeBackendLog(`[rollback] 快照准备失败后恢复后端失败：${restartError instanceof Error ? restartError.message : restartError}\n`) }
    }
    if (!migrationStarted) cancelPreparedRollback()
    throw error
  } finally {
    migrationStopInProgress = false
  }
}

/** 触发回滚但吞掉自身错误，避免回滚失败导致二次崩溃 */
export function triggerRollbackSafe(reason: string): Promise<RollbackTriggerResult | null> {
  if (rollbackAttempt) return rollbackAttempt
  rollbackAttempt = rollbackStoppedBackend(reason).finally(() => { rollbackAttempt = null })
  return rollbackAttempt
}

async function rollbackStoppedBackend(reason: string): Promise<RollbackTriggerResult | null> {
  let scheduled = false
  try {
    if (!checkPendingRollback()) return { mode: 'none', scheduled: false }
    migrationStopInProgress = true
    await stopBackend()
    const result = await triggerRollback(reason, () => handoffModelUsageLedger(
      backendExecutable(), app.getPath('userData'), desktopBackendEnv({
        ...sanitizeBackendProxyEnv(process.env),
        XCAGI_DESKTOP_MODE: '1', XCAGI_DATA_DIR: app.getPath('userData'), PYTHONUTF8: '1',
      }, isDesktopPackaged() ? undefined : repoRoot(), isDesktopPackaged() ? process.resourcesPath : undefined),
    ))
    scheduled = result.scheduled
    writeBackendLog(`[rollback] 已触发回滚 mode=${result.mode} scheduled=${result.scheduled}：${reason}\n`)
    return result
  } catch (e) {
    writeBackendLog(`[rollback] 回滚失败：${e instanceof Error ? e.message : e}\n`)
    return null
  } finally {
    // A full rollback helper waits for Electron to quit. Keep its writer stopped.
    migrationStopInProgress = scheduled
  }
}

function runBackendMigration(): Promise<string> {
  const executable = backendExecutable()
  return new Promise((resolve, reject) => {
    const child = spawn(executable.command, [...executable.args, '--migrate-only', '--backup'], {
      cwd: executable.cwd,
      env: desktopBackendEnv({
        ...sanitizeBackendProxyEnv(process.env),
        XCAGI_DESKTOP_MODE: '1',
        XCAGI_DATA_DIR: app.getPath('userData'),
        XCAGI_UVICORN_RELOAD: '0',
        XCAGI_GLOBAL_RATE_LIMIT: '0',
        XCAGI_PARENT_PID: String(process.pid),
        ...backendEditionEnv(),
        PYTHONUTF8: '1'
      }, isDesktopPackaged() ? undefined : repoRoot(), isDesktopPackaged() ? process.resourcesPath : undefined),
      windowsHide: true
    })
    desktopRuntime.backendMigrationProcess = child
    const outputLimit = 64 * 1024
    const decoder = new StringDecoder('utf8')
    let stderr = Buffer.alloc(0)
    let stdout = ''
    let databaseBackupPath = ''
    let failure: Error | null = null
    let settled = false
    let exited = false
    const deadline = setTimeout(() => fail(new Error(`数据库迁移在 180000ms 内未完成：${stderr}`)), 180_000)
    const finish = (error?: Error) => {
      if (settled) return
      settled = true
      clearTimeout(deadline)
      child.stdout.removeListener('data', onStdout)
      child.stderr.removeListener('data', onStderr)
      child.removeListener('error', onError)
      child.removeListener('exit', onExit)
      child.removeListener('close', onClose)
      if (desktopRuntime.backendMigrationProcess === child && exited) desktopRuntime.backendMigrationProcess = null
      if (error) reject(error)
      else resolve(databaseBackupPath)
    }
    const fail = (error: unknown) => {
      if (settled || failure) return
      failure = error instanceof Error ? error : new Error(String(error))
      // Use the same owned process/tree shutdown as quit and rollback. A kill
      // timeout retains the child reference, preventing another writer or update.
      void stopBackend().then(() => finish(failure!), stopError => finish(new Error(
        `${failure!.message}；迁移进程清理失败：${stopError instanceof Error ? stopError.message : String(stopError)}`,
      )))
    }
    const consumeLine = (line: string) => {
      if (Buffer.byteLength(line, 'utf8') > outputLimit) throw new Error('数据库迁移输出行超过 64 KiB 安全边界。')
      const prefix = 'XCAGI_MIGRATION_BACKUP='
      if (databaseBackupPath || !line.startsWith(prefix)) return
      const candidate = line.slice(prefix.length).replace(/\r$/, '')
      if (candidate) {
        attachDatabaseBackupToRollback(candidate)
        databaseBackupPath = candidate
      }
    }
    const onStderr = (data: Buffer) => {
      stderr = data.length >= outputLimit
        ? Buffer.from(data.subarray(-outputLimit))
        : Buffer.concat([stderr.subarray(Math.max(0, stderr.length + data.length - outputLimit)), data])
      relayBackendOutput('stderr', data, isDesktopPackaged(), writeBackendLog, 'migrate')
    }
    const onStdout = (data: Buffer) => {
      relayBackendOutput('stdout', data, isDesktopPackaged(), writeBackendLog, 'migrate')
      if (failure || databaseBackupPath) return
      try {
        stdout += decoder.write(data)
        let end: number
        while ((end = stdout.indexOf('\n')) !== -1) {
          consumeLine(stdout.slice(0, end))
          stdout = stdout.slice(end + 1)
        }
        if (Buffer.byteLength(stdout, 'utf8') > outputLimit) throw new Error('数据库迁移输出行超过 64 KiB 安全边界。')
      } catch (error) { fail(error) }
    }
    const onExit = () => { exited = true }
    const onError = (error: Error) => { if (!child.pid) { exited = true; finish(error) } else fail(error) }
    const onClose = (code: number | null) => {
      exited = true
      if (failure) return
      try {
        if (!databaseBackupPath) consumeLine(stdout + decoder.end())
      } catch (error) { fail(error); return }
      finish(code === 0 ? undefined : new Error(`数据库迁移失败（code=${code}）: ${stderr}`))
    }
    child.stderr.on('data', onStderr)
    child.stdout.on('data', onStdout)
    child.on('error', onError)
    child.on('exit', onExit)
    child.on('close', onClose)
  })
}

export function stopBackend(): Promise<void> {
  backendStartGeneration += 1
  if (backendStopAttempt) return backendStopAttempt
  backendStopAttempt = stopBackendProcess().finally(() => { backendStopAttempt = null })
  return backendStopAttempt
}

async function stopBackendProcess(): Promise<void> {
  desktopRuntime.verifiedBackendProcess = null
  if (backendRestartTimer) { clearTimeout(backendRestartTimer); backendRestartTimer = null }
  let failure: Error | null = null
  for (const key of ['backendProcess', 'backendMigrationProcess'] as const) {
    const child = desktopRuntime[key]
    if (!child) continue
    desktopRuntime[key] = null
    markBackendStopRequested(child)
    writeBackendLog(`[${new Date().toISOString()}] ${key === 'backendProcess' ? 'backend' : 'migration'} stop requested\n`)
    const observedExit = () => typeof child.exitCode === 'number' || typeof child.signalCode === 'string'
    let result = 'already-exited'
    try {
      if (!observedExit() && process.platform === 'win32' && child.pid) {
        const exited = waitForChildExit(child, 2500)
        await new Promise<void>(resolve => {
          execFile('taskkill', ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true, timeout: 2500 }, () => resolve())
        })
        if (!await exited && !observedExit()) throw new Error('Windows 后端未能在 2.5 秒内退出，已中止更新快照和数据库迁移。')
        result = 'killed'
      } else {
        result = await terminateChildProcess(child)
        if (result === 'kill-timeout' && !observedExit()) throw new Error('后端仍未退出，已中止账本交接和回滚。')
        if (result === 'kill-timeout') result = 'already-exited'
      }
    } catch (error) {
      clearBackendStopRequest(child)
      if (desktopRuntime[key] === null) desktopRuntime[key] = child
      const reason = error instanceof Error ? error : new Error(String(error))
      failure = failure ? new Error(`${failure.message}；${key}: ${reason.message}`) : reason
      continue
    }
    writeBackendLog(`[${new Date().toISOString()}] backend log closed result=${result}\n`)
  }
  if (failure) throw failure
}

/**
 * Attach an async dialog to a live window: showErrorBox and unparented macOS
 * NSAlert block quit and rollback. With no window, preserve the error in the log.
 */
function showBackendErrorBox(message: string, detail: string): void {
  const win = BrowserWindow.getAllWindows().find(candidate => !candidate.isDestroyed())
  if (win) {
    void dialog.showMessageBox(win, { type: 'error', title: APP_NAME, message, detail })
    return
  }
  writeBackendLog(`[error] ${message} — ${detail}\n`)
}

/** 上一轮后端是否**确实健康过**且健康运行已超过稳定窗口。 */
function backendWasStable(uptimeMs: number): boolean {
  const healthMs = desktopRuntime.startupMarks.backendHealthMs
  if (typeof healthMs !== 'number') {
    return false
  }
  return uptimeMs - healthMs >= BACKEND_STABLE_WINDOW_MS
}

export function handleBackendSpawnError(error: Error): void {
  desktopRuntime.backendProcess = null
  writeBackendLog(`[error] backend spawn failed: ${error.message}\n`)
  if (app.isQuitting) {
    return
  }
  showBackendErrorBox('后端服务启动失败', `后端服务启动失败：${error.message}\n\n应用将退出，请重启 XCAGI。`)
  // 提示已非阻塞，quit 不再依赖用户点击对话框，退出必然发生。
  app.quit()
}

export async function waitForPostUpdateStartupStability(
  durationMs = POST_UPDATE_STABILITY_MS,
): Promise<void> {
  const deadline = Date.now() + durationMs
  while (Date.now() < deadline) {
    if (!desktopRuntime.backendProcess) {
      throw new Error('更新后观察期内 backend 进程退出')
    }
    if (!desktopRuntime.mainWindow || desktopRuntime.mainWindow.isDestroyed()) {
      throw new Error('更新后观察期内主窗口退出')
    }
    if (desktopRuntime.rendererFailedDuringStartup) {
      throw new Error('更新后观察期内 renderer 进程崩溃')
    }
    await new Promise(resolve => setTimeout(resolve, 250))
  }
  await waitForBackendPing(DEFAULT_PORT, 5_000)
}
