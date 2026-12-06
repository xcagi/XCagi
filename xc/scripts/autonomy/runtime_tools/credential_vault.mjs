/**
 * 凭据统一托管（Mac 执行端第一版）：统一读取 + 访问审计 + 任务短期授权 + 脱敏。
 * 审计只记 谁/何时/哪个任务/什么用途/哪个后端/结果，永远不记凭据值。
 * 后端：env、file（目录内一个凭据一个文件，权限须 0600）；vault/kms 只预留接口。
 */
import { createHash } from 'node:crypto';
import { appendFileSync, existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';

export const GRANT_PROMPT_KEY = 'MODSTORE_CREDENTIAL_GRANT';
export const REDACTED = '[REDACTED]';
const NAME_RE = /^[A-Z][A-Z0-9_]{1,127}$/;
const SECRET_NAME_RE = /(PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|APIKEY|PRIVATE_KEY|CREDENTIAL)/i;
const NON_SECRET = new Set(['', '0', '1', 'true', 'false', 'yes', 'no', 'on', 'off', 'none', 'null']);
const KEY_VALUE_RE = /(bearer\s+|(?:api[_-]?key|password|passwd|token|secret|authorization)\s*[:=]\s*(?:bearer\s+)?)[^\s,;'"]+/gi;
const TOKEN_SHAPES_RE = /(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+)/g;

// An environment boundary, not an OS sandbox: local HOME/config access remains trusted.
const RUNTIME_ENV = new Set([
  'PATH', 'HOME', 'USER', 'LOGNAME', 'SHELL', 'TMPDIR', 'TMP', 'TEMP', 'LANG',
  'LC_ALL', 'LC_CTYPE', 'TZ', 'TERM', 'COLORTERM', 'NO_COLOR', 'CI',
  'SystemRoot', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'USERPROFILE',
  'APPDATA', 'LOCALAPPDATA', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
]);
const MODEL_AUTH = {
  codex: ['OPENAI_API_KEY', 'CODEX_API_KEY'],
  cursor: ['CURSOR_API_KEY'],
  claude_code: ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'],
  trae: ['TRAE_API_KEY'],
  opencode: ['OPENCODE_API_KEY'],
};
const MODEL_CONFIG = {
  codex: ['CODEX_HOME', 'OPENAI_BASE_URL', 'OPENAI_ORG_ID', 'OPENAI_PROJECT_ID', 'DEVFLEET_CODEX_API_KEY_ENV'],
  claude_code: ['CLAUDE_CONFIG_DIR', 'ANTHROPIC_BASE_URL'],
  opencode: ['OPENCODE_CONFIG', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
    'DEVFLEET_FORCE_OPENCODE', 'DEVFLEET_OPENCODE_AGENT', 'DEVFLEET_OPENCODE_SANDBOX_ENTRY',
    'PARA_PLATFORM_GATEWAY_URL', 'PARA_OPENCODE_MODEL', 'PARA_PLATFORM_POOL', 'PARA_PLATFORM_MODEL', 'PARA_OPENCODE_FREE_MODEL'],
};

/** Prompt text cannot confer authority: only narrow the built-in model-auth set. */
export function modelChildEnv(baseEnv, { tool = '', scopes = null } = {}) {
  const auth = MODEL_AUTH[tool] || [];
  if (tool === 'codex' && baseEnv.DEVFLEET_CODEX_API_KEY_ENV
      && !auth.includes(baseEnv.DEVFLEET_CODEX_API_KEY_ENV.trim())) {
    throw new Error('Unsupported Codex credential alias; use OPENAI_API_KEY or CODEX_API_KEY');
  }
  const allowed = new Set([...RUNTIME_ENV, ...(MODEL_CONFIG[tool] || []),
    ...auth.filter(key => scopes === null || scopes.includes(key))]);
  return Object.fromEntries(Object.entries(baseEnv).filter(([key]) => allowed.has(key)));
}

export function envBackend(env = process.env) {
  return { name: 'env', fetch: (name) => String(env[name] || '').trim() || null };
}

export function fileBackend(directory) {
  return {
    name: 'file',
    fetch(name) {
      const path = join(directory, name);
      if (!existsSync(path)) return null;
      if (process.platform !== 'win32' && (statSync(path).mode & 0o077)) {
        throw new Error(`凭据文件权限过宽（须 0600）：${name}`);
      }
      return readFileSync(path, 'utf8').trim() || null;
    },
  };
}

export function reservedBackend(name) {
  return { name, fetch() { throw new Error(`凭据后端 ${name} 尚未实现（预留接口）`); } };
}

export function defaultBackends(env = process.env) {
  const fileDir = String(env.XCMAX_CREDENTIAL_FILE_DIR || '').trim();
  const order = String(env.XCMAX_CREDENTIAL_BACKENDS || '').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
  const names = order.length ? order : (fileDir ? ['file', 'env'] : ['env']);
  return names.map((name) => {
    if (name === 'env') return envBackend(env);
    if (name === 'file') {
      if (!fileDir) throw new Error('选用 file 后端但未配置 XCMAX_CREDENTIAL_FILE_DIR');
      return fileBackend(fileDir);
    }
    if (name === 'vault' || name === 'kms') return reservedBackend(name);
    throw new Error(`未知凭据后端：${name}`);
  });
}

export function parseCredentialGrant(text) {
  const lines = String(text || '').split(/\r?\n/).filter(line => line.startsWith(`${GRANT_PROMPT_KEY}=`));
  if (lines.length === 0) return null;
  if (lines.length !== 1) throw new Error('ambiguous_credential_grant');
  const [line] = lines;
  let raw;
  try {
    raw = JSON.parse(line.slice(GRANT_PROMPT_KEY.length + 1));
  } catch {
    throw new Error('invalid_credential_grant');
  }
  if (!raw || typeof raw.grant_id !== 'string' || !raw.grant_id.trim()
      || !['string', 'number'].includes(typeof raw.task_id) || !String(raw.task_id).trim()
      || !Number.isFinite(raw.expires_at) || !Array.isArray(raw.scopes)
      || !raw.scopes.every(scope => typeof scope === 'string' && NAME_RE.test(scope))) {
    throw new Error('invalid_credential_grant');
  }
  return { grant_id: raw.grant_id, task_id: String(raw.task_id), scopes: raw.scopes, expires_at: raw.expires_at };
}

export function envSecretValues(env = process.env) {
  return Object.entries(env)
    .filter(([key, value]) => SECRET_NAME_RE.test(key) && String(value || '').trim().length >= 8
      && !NON_SECRET.has(String(value).trim().toLowerCase()))
    .map(([, value]) => String(value).trim());
}

export function redactSecrets(text, { env = process.env, extraValues = [] } = {}) {
  let out = String(text ?? '');
  if (!out) return out;
  const values = [...new Set([...extraValues, ...envSecretValues(env)])].filter((v) => v && v.length >= 6);
  values.sort((a, b) => b.length - a.length);
  for (const value of values) out = out.split(value).join(REDACTED);
  return out.replace(KEY_VALUE_RE, (_m, prefix) => `${prefix}${REDACTED}`).replace(TOKEN_SHAPES_RE, REDACTED);
}

export function redactPayloadStrings(value, options = {}, depth = 0) {
  if (typeof value === 'string') return redactSecrets(value, options);
  if (depth > 5 || value === null || typeof value !== 'object') return value;
  if (Array.isArray(value)) return value.map((item) => redactPayloadStrings(item, options, depth + 1));
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, redactPayloadStrings(v, options, depth + 1)]));
}

export function createCredentialVault({
  actor = 'para_e2e_agent',
  env = process.env,
  backends,
  auditPath = env.XCMAX_CREDENTIAL_AUDIT_LOG || join(homedir(), '.xcmax', 'credential-audit.jsonl'),
  now = () => Date.now(),
} = {}) {
  const known = new Set();
  const revoked = new Set();
  const leases = new WeakMap();
  const attemptPath = task => {
    const identity = JSON.stringify([String(task.task_id), String(task.subtask_id), String(task.attempt ?? 1)]);
    return join(`${auditPath}.attempts`, createHash('sha256').update(identity).digest('hex'));
  };
  const revocationPath = taskId => join(`${auditPath}.revoked`,
    createHash('sha256').update(String(taskId)).digest('hex'));

  function audit(event, fields = {}) {
    const record = { ts: new Date(now()).toISOString(), event, actor, pid: process.pid };
    for (const [key, value] of Object.entries(fields)) {
      if (/value/i.test(key) || value === undefined || value === null) continue;
      record[key] = typeof value === 'string' ? value.slice(0, 300) : value;
    }
    try {
      mkdirSync(dirname(auditPath), { recursive: true });
      appendFileSync(auditPath, `${JSON.stringify(record)}\n`, { mode: 0o600, flush: true });
    } catch {
      throw new Error('credential_audit_unavailable');
    }
    return record;
  }

  function claimAttempt(task, grant) {
    if (!task?.task_id || !task?.subtask_id) {
      if (grant) throw new Error('credential_attempt_identity_required');
      return true;
    }
    const path = attemptPath(task);
    if (statSync(path, { throwIfNoEntry: false })) return false;
    const status = grantStatus(grant, task.task_id);
    const fields = { task_id: task.task_id, subtask_id: task.subtask_id, attempt: task.attempt ?? 1,
      grant_id: grant?.grant_id, grant_status: status };
    if (status !== 'none' && status !== 'active') {
      audit('grant_claim', { ...fields, outcome: 'denied' });
      throw new Error(`credential_grant_${status}`);
    }
    if (!grant) return true;
    // Claim before touching the workspace. Other workers, including after a
    // crash or a redelivery stripped of its grant, must reconcile this attempt.
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    try {
      writeFileSync(path, JSON.stringify({ state: 'claimed', grant_id: grant.grant_id }) + '\n',
        { mode: 0o600, flag: 'wx', flush: true });
    } catch (error) {
      if (error.code === 'EEXIST') return false;
      throw error;
    }
    audit('grant_claim', { ...fields, outcome: 'allowed' });
    leases.set(task, { grantId: grant.grant_id, state: 'active' });
    return true;
  }

  function finishAttempt(task) {
    const lease = leases.get(task);
    if (!lease) {
      if (task?.task_id && task?.subtask_id && statSync(attemptPath(task), { throwIfNoEntry: false })) {
        throw new Error('credential_release_unconfirmed');
      }
      return;
    }
    if (lease.state === 'released') return;
    if (lease.state !== 'active') throw new Error('credential_release_unconfirmed');
    // Fence reads immediately. If the receipt fails, keep the original work
    // and its claim, and never publish a terminal result for this attempt.
    lease.state = 'release_unconfirmed';
    audit('grant_release', { task_id: task.task_id, subtask_id: task.subtask_id,
      attempt: task.attempt ?? 1, grant_id: lease.grantId, reason: 'attempt_finished' });
    lease.state = 'released';
  }

  function grantStatus(grant, taskId, task) {
    if (taskId && (revoked.has(String(taskId))
        || statSync(revocationPath(taskId), { throwIfNoEntry: false }))) return 'revoked';
    if (task && task.task_id && task.subtask_id) {
      if (String(task.task_id) !== String(taskId)) return 'task_mismatch';
      const lease = leases.get(task);
      if (lease?.state === 'active') {
        if (lease.grantId !== grant?.grant_id) return 'grant_mismatch';
      } else if (lease || statSync(attemptPath(task), { throwIfNoEntry: false })) {
        return 'attempt_closed';
      }
    }
    if (!grant) return 'none';
    if (!taskId || grant.task_id !== String(taskId)) return 'task_mismatch';
    return now() >= grant.expires_at * 1000 ? 'expired' : 'active';
  }

  function getCredential(name, { taskId, task, purpose, aliases = [], grant = null, fallback = null, required = false } = {}) {
    if (!NAME_RE.test(name || '')) throw new Error('凭据名须为大写下划线变量名');
    if (!String(taskId || '').trim() || !String(purpose || '').trim()) {
      throw new Error('getCredential 需要 taskId 与 purpose 用于审计');
    }
    if (!aliases.every(alias => typeof alias === 'string' && NAME_RE.test(alias))) {
      throw new Error('invalid_credential_alias');
    }
    const base = { credential: name, task_id: taskId, purpose, grant_id: grant?.grant_id };
    const status = grantStatus(grant, taskId, task);
    let reason = '';
    if (status !== 'none' && status !== 'active') reason = status;
    else if (grant && !grant.scopes.includes(name)) reason = 'out_of_scope';
    if (reason) {
      audit('access', { ...base, outcome: 'denied', reason });
      throw new Error(`任务授权不允许读取 ${name}：${reason}`);
    }
    for (const candidate of [name, ...aliases]) {
      if (grant && !grant.scopes.includes(candidate)) continue;
      for (const backend of backends || defaultBackends(env)) {
        const value = backend.fetch(candidate);
        if (value) {
          if (value.length >= 6) known.add(value);
          audit('access', { ...base, outcome: 'hit', backend: backend.name, resolved: candidate, grant_id: grant?.grant_id });
          return value;
        }
      }
    }
    if (!grant && typeof fallback === 'function') {
      const value = fallback();
      if (value) {
        if (String(value).length >= 6) known.add(String(value));
        audit('access', { ...base, outcome: 'hit', backend: 'fallback' });
        return String(value);
      }
    }
    audit('access', { ...base, outcome: 'miss' });
    if (required) throw new Error(`凭据 ${name} 未配置`);
    return null;
  }

  /** Model auth only by default; grants narrow, never add publisher/admin credentials. */
  function childEnv(baseEnv, grant, { taskId = '', tool = '', task } = {}) {
    const status = grantStatus(grant, taskId, task);
    const scopes = !grant ? null : (status === 'active' ? grant.scopes : []);
    const out = modelChildEnv(baseEnv, { tool, scopes });
    let denial = '';
    if (status !== 'active' && status !== 'none') denial = `credential_grant_${status}`;
    else if (grant && MODEL_AUTH[tool] && !MODEL_AUTH[tool].some(name => out[name])) {
      denial = 'model_credential_not_granted';
    }
    audit('child_env', {
      task_id: taskId || grant?.task_id || 'unknown', purpose: `tool:${tool || 'unknown'}`,
      mode: 'model_allowlist', grant_id: grant?.grant_id, grant_status: status,
      outcome: denial ? 'denied' : 'allowed', reason: denial || undefined,
      stripped_count: Object.keys(baseEnv).length - Object.keys(out).length,
    });
    if (denial) throw new Error(denial);
    return out;
  }

  function revokeTask(taskId, reason = 'task_finished') {
    const key = String(taskId || '').trim();
    if (!key) return;
    revoked.add(key);
    // The task ID in the dispatch envelope is stable across restarts. A marker
    // blocks later use even if the original grant is omitted on redelivery.
    const marker = revocationPath(key);
    mkdirSync(dirname(marker), { recursive: true, mode: 0o700 });
    writeFileSync(marker, '', { mode: 0o600, flush: true });
    audit('grant_revoke', { task_id: key, reason });
  }

  return {
    audit,
    childEnv,
    claimAttempt,
    finishAttempt,
    getCredential,
    grantStatus,
    revokeTask,
    redact: (text) => redactSecrets(text, { env, extraValues: [...known] }),
    redactPayload: (payload) => redactPayloadStrings(payload, { env, extraValues: [...known] }),
  };
}
