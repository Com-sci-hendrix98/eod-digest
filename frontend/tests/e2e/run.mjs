import { spawn, spawnSync } from 'node:child_process'
import { createServer } from 'node:net'
import { mkdtemp, mkdir, rm } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const repoDir = resolve(frontendDir, '..')
const backendDir = join(repoDir, 'backend')
const runtimeDir = await mkdtemp(join(tmpdir(), 'eod-playwright-'))
const databasePath = join(runtimeDir, 'eod-browser-test.sqlite3')
const resultsDir = join(runtimeDir, 'results')
const python = process.platform === 'win32'
  ? join(backendDir, '.venv', 'Scripts', 'python.exe')
  : join(backendDir, '.venv', 'bin', 'python')
const children = []

if (!existsSync(python)) {
  console.error(`Backend virtual environment Python was not found: ${python}`)
  await rm(runtimeDir, { recursive: true, force: true })
  process.exit(1)
}
await mkdir(resultsDir)

function spawnLogged(command, args, options, label) {
  const child = spawn(command, args, { ...options, stdio: ['ignore', 'pipe', 'pipe'] })
  const record = { child, stdout: '', stderr: '', label }
  children.push(record)
  child.stdout.setEncoding('utf8')
  child.stderr.setEncoding('utf8')
  child.stdout.on('data', data => {
    record.stdout += data
    for (const line of data.trimEnd().split(/\r?\n/)) if (line) console.log(`[${label}] ${line}`)
  })
  child.stderr.on('data', data => {
    record.stderr += data
    for (const line of data.trimEnd().split(/\r?\n/)) if (line) console.error(`[${label}:err] ${line}`)
  })
  record.closed = new Promise(resolveClosed => child.once('close', (code, signal) => resolveClosed({ code, signal })))
  return record
}

async function waitForLine(record, pattern, description, timeoutMs = 20_000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
   const cleanOutput = record.stdout.replace(/\x1B\[[0-?]*[ -/]*[@-~]/g, '')
const match = cleanOutput.match(pattern)
    if (match) return match
    if (record.child.exitCode !== null || record.child.signalCode !== null) {
      throw new Error(`${record.label} exited before reporting ${description}.\n${record.stderr}`)
    }
    await new Promise(resolveWait => setTimeout(resolveWait, 50))
  }
  throw new Error(`Timed out waiting for ${record.label} to report ${description}.\n${record.stderr}`)
}

function listenerPids(port) {
  const result = process.platform === 'win32'
    ? spawnSync('netstat', ['-ano', '-p', 'tcp'], { encoding: 'utf8', timeout: 5000 })
    : spawnSync('netstat', ['-lntp'], { encoding: 'utf8', timeout: 5000 })
  if (result.error || result.status !== 0) {
    throw new Error(`Could not verify listener ownership with netstat: ${result.error?.message ?? result.stderr}`)
  }
  const pids = new Set()
  for (const line of result.stdout.split(/\r?\n/)) {
    const columns = line.trim().split(/\s+/)
    if (columns.length < 4 || !/LISTEN/i.test(line)) continue
    const localAddress = columns[1]
    if (Number(localAddress?.slice(localAddress.lastIndexOf(':') + 1)) !== port) continue
    const pid = Number(columns.at(-1))
    if (Number.isInteger(pid) && pid > 0) pids.add(pid)
  }
  return [...pids]
}

async function verifyListener(port, expectedPid, label) {
  const deadline = Date.now() + 5000
  let found = []
  while (Date.now() < deadline) {
    found = listenerPids(port)
    if (found.length) break
    await new Promise(resolveWait => setTimeout(resolveWait, 100))
  }
  if (found.length !== 1 || found[0] !== expectedPid) {
    throw new Error(`${label} listener ownership mismatch on ${port}: expected PID ${expectedPid}, found ${found.join(', ') || 'none'}.`)
  }
  console.log(`[ownership] ${label} port ${port} is listening under PID ${expectedPid}.`)
}

async function selectAvailablePort() {
  const reservation = createServer()
  await new Promise((resolveListen, rejectListen) => {
    reservation.once('error', rejectListen)
    reservation.listen(0, '127.0.0.1', resolveListen)
  })
  const port = reservation.address().port
  await new Promise((resolveClose, rejectClose) => reservation.close(error => error ? rejectClose(error) : resolveClose()))
  return port
}

async function stopOwned(record) {
  if (!record || record.child.exitCode !== null || record.child.signalCode !== null) return true
  record.child.kill('SIGTERM')
  const first = await Promise.race([
    record.closed.then(() => true),
    new Promise(resolveWait => setTimeout(() => resolveWait(false), 4000)),
  ])
  if (first) return true
  record.child.kill('SIGKILL')
  return Promise.race([
    record.closed.then(() => true),
    new Promise(resolveWait => setTimeout(() => resolveWait(false), 2000)),
  ])
}

let runExit = 1
let cleanupComplete = true
try {
  const backendEnv = {
    ...process.env,
    EOD_DATABASE: databasePath,
    OPENAI_API_KEY: '',
    OPENAI_PRICING_MODEL: '',
    OPENAI_INPUT_PRICE_PER_MILLION_TOKENS: '',
    OPENAI_CACHED_INPUT_PRICE_PER_MILLION_TOKENS: '',
    OPENAI_OUTPUT_PRICE_PER_MILLION_TOKENS: '',
    OPENAI_PRICING_SOURCE: '',
    OPENAI_PRICING_EFFECTIVE_DATE: '',
    PYTHONDONTWRITEBYTECODE: '1',
  }
  const backend = spawnLogged(python, [join(backendDir, 'tests', 'browser_e2e_server.py'), '--port', '0'],
    { cwd: backendDir, env: backendEnv }, 'mock-backend')
  const backendPid = Number((await waitForLine(backend, /^MOCK_SERVER_PID=(\d+)$/m, 'Python PID'))[1])
  const backendParentPid = Number((await waitForLine(backend, /^MOCK_SERVER_PARENT_PID=(\d+)$/m, 'Python parent PID'))[1])
  const backendExecutable = (await waitForLine(backend, /^MOCK_SERVER_EXECUTABLE=(.+)$/m, 'Python executable'))[1]
  const backendPort = Number((await waitForLine(backend, /^MOCK_SERVER_BOUND_PORT=(\d+)$/m, 'bound port'))[1])
  backend.port = backendPort
  const socketFd = Number((await waitForLine(backend, /^MOCK_SERVER_SOCKET_FD=(\d+)$/m, 'socket descriptor'))[1])
  const accepting = (await waitForLine(backend, /^MOCK_SERVER_SOCKET_ACCEPTING=(\d+)$/m, 'accepting state'))[1]
  const socketOpen = (await waitForLine(backend, /^MOCK_SERVER_SOCKET_OPEN=(True|False)$/m, 'socket state'))[1]
  const databaseReported = (await waitForLine(backend, /^MOCK_SERVER_DATABASE_PATH=(.+)$/m, 'database path'))[1]
  const sameExecutable = resolve(backendExecutable).toLowerCase() === resolve(python).toLowerCase()
  const pidRelationshipVerified = backendPid === backend.child.pid || backendParentPid === backend.child.pid
  if (!pidRelationshipVerified || !sameExecutable || backendPort <= 0 || socketFd < 0 || accepting !== '1' || socketOpen !== 'True') {
    throw new Error('Mock backend PID, bound socket or accepting-state verification failed.')
  }
  console.log(`[ownership] launcher PID ${backend.child.pid}; Python PID ${backendPid}; parent PID ${backendParentPid}; executable ${backendExecutable}.`)
  if (resolve(databaseReported) !== resolve(databasePath) || resolve(databasePath) === resolve(join(backendDir, 'eod.sqlite3'))) {
    throw new Error('Mock backend database isolation verification failed.')
  }
  await verifyListener(backendPort, backendPid, 'mock backend')

  const vitePortRequested = await selectAvailablePort()
  const vite = spawnLogged(process.execPath, [
    join(frontendDir, 'node_modules', 'vite', 'bin', 'vite.js'),
    '--config', join(frontendDir, 'playwright.vite.config.ts'),
    '--configLoader', 'runner', '--host', '127.0.0.1', '--port', String(vitePortRequested), '--strictPort',
  ], {
    cwd: frontendDir,
    env: { ...process.env, OPENAI_API_KEY: '', EOD_E2E_API_PORT: String(backendPort) },
  }, 'vite')
  vite.port = vitePortRequested
  const viteUrl = (await waitForLine(vite, /Local:\s+(http:\/\/127\.0\.0\.1:\d+\/?)/, 'local URL'))[1]
  const vitePort = Number(new URL(viteUrl).port)
  vite.port = vitePort
  if (vitePort !== vitePortRequested || vite.child.pid <= 0) {
    throw new Error(`Vite used unexpected port ${vitePort}; requested strict port ${vitePortRequested}.`)
  }
  await verifyListener(vitePort, vite.child.pid, 'Vite')
  await new Promise(resolveWait => setTimeout(resolveWait, 500))
  if (vite.child.exitCode !== null || vite.child.signalCode !== null) {
    throw new Error(`Vite exited immediately after listener verification.\n${vite.stderr}`)
  }
  await verifyListener(vitePort, vite.child.pid, 'Vite before browser launch')

  const playwrightEnv = {
    ...process.env,
    EOD_E2E_BASE_URL: viteUrl,
    EOD_E2E_DATABASE: databasePath,
    EOD_E2E_OUTPUT_DIR: resultsDir,
    OPENAI_API_KEY: '',
  }
  delete playwrightEnv.FORCE_COLOR
  delete playwrightEnv.NO_COLOR
  const playwright = spawnLogged(process.execPath, [
    join(frontendDir, 'node_modules', '@playwright', 'test', 'cli.js'),
    'test', '--config', join(frontendDir, 'playwright.config.ts'),
    ...process.argv.slice(2),
  ], { cwd: frontendDir, env: playwrightEnv }, 'playwright')
  const result = await playwright.closed
  if (result.code !== 0) throw new Error(`Playwright exited with code ${result.code ?? result.signal}.`)
  runExit = 0
} catch (error) {
  console.error(`[e2e] FAIL: ${error instanceof Error ? error.message : String(error)}`)
} finally {
  for (const record of [...children].reverse()) {
    const stopped = await stopOwned(record)
    if (!stopped) {
      cleanupComplete = false
      console.error(`[cleanup] Could not confirm exit for suite-owned ${record.label} PID ${record.child.pid}.`)
    } else {
      console.log(`[cleanup] ${record.label} process ${record.child.pid} exited.`)
      if (record.port) {
        const remaining = listenerPids(record.port)
        if (remaining.length) {
          cleanupComplete = false
          console.error(`[cleanup] ${record.label} port ${record.port} still has listener PID(s) ${remaining.join(', ')}; no process was stopped by port.`)
        } else {
          console.log(`[cleanup] ${record.label} port ${record.port} has no listener.`)
        }
      }
    }
  }
  if (cleanupComplete) {
    if (runExit === 0) {
      await rm(runtimeDir, { recursive: true, force: true })
      console.log('[cleanup] Isolated database and test artifacts removed.')
    } else {
      await rm(databasePath, { force: true })
      console.error(`[cleanup] Isolated database removed; Playwright failure diagnostics retained at ${resultsDir}.`)
    }
  } else {
    console.error(`[cleanup] Temporary artifacts retained for diagnosis at ${runtimeDir}.`)
  }
}

if (!cleanupComplete) runExit = 1
process.exitCode = runExit
