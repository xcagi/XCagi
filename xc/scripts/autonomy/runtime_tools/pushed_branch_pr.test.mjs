import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import {
  buildPushedPrRequest, describePushedPrFailure, ensurePullRequestForPushedBranch,
  parseGithubRepoFull, pushedPrBaseBranch, requirePrUrlAfterPush, shouldOpenPrForPushedTask,
} from './pushed_branch_pr.mjs';

const task = {
  task_id: 'f71572cc', subtask_id: '09d6d188', work_branch: 'devfleet/codex/sub-1-adc0ac',
  base_branch: 'main', repo_url: 'https://github.com/42433422/XCMAX.git', auto_merge: false,
  title: '工单 40 提交人身份', description: '客户原文不应进入 PR 正文',
};

test('auto_merge=0 的 GitHub 代码任务 push 后必须开 PR；auto_merge=true 交给 merge-worker', () => {
  assert.deepEqual(shouldOpenPrForPushedTask(task, {}), { open: true, reason: '' });
  assert.equal(shouldOpenPrForPushedTask({ ...task, auto_merge: true }, {}).open, false);
  assert.equal(shouldOpenPrForPushedTask(task, { DEVFLEET_OPEN_PR_ON_PUSH: '0' }).reason, 'disabled_by_env');
  assert.equal(shouldOpenPrForPushedTask({ ...task, repo_url: '/tmp/bare.git' }, {}).reason, 'not_github_repo');
  assert.equal(parseGithubRepoFull('git@github.com:42433422/XCMAX.git'), '42433422/XCMAX');
  assert.equal(pushedPrBaseBranch({ base_branch: 'a'.repeat(40) }), 'main');
});

test('PR 带 hold-merge、不开 auto-merge，标题正文不含任务标题与描述', async () => {
  const calls = [];
  const result = await ensurePullRequestForPushedBranch(buildPushedPrRequest(task), async (args) => {
    calls.push(args);
    return args[1] === 'list' ? '[]' : 'https://github.com/42433422/XCMAX/pull/2411\n';
  });
  assert.deepEqual(result, { url: 'https://github.com/42433422/XCMAX/pull/2411', number: '2411', created: true });
  const create = calls[1];
  assert.equal(create[create.indexOf('--label') + 1], 'hold-merge'); assert.equal(create.includes('--auto'), false);
  assert.equal(create[create.indexOf('--body') + 1].includes('客户原文'), false);
  assert.equal(create[create.indexOf('--title') + 1], 'devfleet: Para 任务 f71572cc 产物（devfleet/codex/sub-1-adc0ac）');
});

test('已有 open PR 时复用，不重复创建；gh 认证失败给出明确原因', async () => {
  const result = await ensurePullRequestForPushedBranch(buildPushedPrRequest(task), async (args) => {
    assert.equal(args[1], 'list');
    return '[{"number":2410,"url":"https://github.com/42433422/XCMAX/pull/2410"}]';
  });
  assert.equal(result.created, false);
  assert.match(describePushedPrFailure(new Error('HTTP 401: Bad credentials')), /GitHub 认证失败/);
});

test('GitHub 临时执行器的 PR 引用原 Issue，保留客户验收与仓库边界', () => {
  const env = { GITHUB_ACTIONS: 'true', GITHUB_REPOSITORY: '42433422/XCMAX', PARA_GITHUB_ISSUE_NUMBER: '123' };
  const request = buildPushedPrRequest(task, env);
  assert.match(request.body, /Refs #123/);
  assert.doesNotMatch(request.body, /Closes|客户原文|提交人身份/);
  assert.doesNotMatch(buildPushedPrRequest(task, { ...env, GITHUB_REPOSITORY: 'elsewhere/repo' }).body, /Refs/);
});

test('系统侧硬门：该开 PR 却没有 URL 必须 fail-closed', () => {
  assert.equal(requirePrUrlAfterPush(task, '').ok, false);
  assert.match(requirePrUrlAfterPush(task, '').reason, /pushed_without_pr/);
  assert.equal(requirePrUrlAfterPush(task, 'https://github.com/42433422/XCMAX/pull/1').ok, true);
  assert.equal(requirePrUrlAfterPush({ ...task, auto_merge: true }, '').ok, true);
});


async function settlePushedTask(prUrl, finishAttempt) {
  const source = readFileSync(new URL('./para_e2e_agent.mjs', import.meta.url), 'utf8');
  const section = (start, end) => {
    const declaration = name => source.match(new RegExp(`^(?:export )?async function ${name}\\(`, 'm'))?.index;
    const begin = declaration(start), finish = declaration(end);
    assert.ok(Number.isInteger(begin) && Number.isInteger(finish) && finish > begin,
      `missing or unordered runtime declarations: ${start}, ${end}`);
    return source.slice(begin, finish);
  };
  const reports = [], messages = [];
  const context = vm.createContext({ requirePrUrlAfterPush, console,
    credentialVault: { finishAttempt },
    taskSignal: () => new AbortController().signal,
    taskRuns: new Map(), executionKey: () => 'isolated-test',
    openPullRequestAfterPush: async () => prUrl, paraReports: { handles: () => true },
    sourceIdentity: async () => ({ head_sha: 'a'.repeat(40) }),
    postTaskReport: async (_, report) => reports.push(report),
    send: (_, message) => messages.push(message), requestMergeOnComplete: async () => {},
  });
  vm.runInContext(section('settleAfterPush', 'openPullRequestAfterPush')
    + section('reportCodeIdentity', 'handleTask'), context);
  const settled = await context.settleAfterPush(null, task, '/task', 'base', true, 'pushed');
  return { settled, reports, messages };
}

test('PR 创建失败时，受管回执和 WebSocket 都只能报告 failed；成功后才可完成', async () => {
  for (const prUrl of ['', 'https://github.com/42433422/XCMAX/pull/1']) {
    const released = [];
    const { settled, reports, messages } = await settlePushedTask(prUrl, attempt => { released.push(attempt); });
    assert.equal(settled, Boolean(prUrl));
    if (!prUrl) assert.deepEqual(released, [task]);
    const expected = prUrl ? 'completed' : 'failed';
    assert.deepEqual(reports.map(report => report.status), [expected]);
    assert.deepEqual(messages.filter(message => message.type === 'task_progress').map(message => message.status), [expected]);
  }
});

test('PR 创建失败且凭据释放未确认时保留待核对回执，不发送 WebSocket 终态', async () => {
  const attempted = [];
  const { settled, reports, messages } = await settlePushedTask('', attempt => {
    attempted.push(attempt);
    throw new Error('credential_release_unconfirmed');
  });
  assert.deepEqual(attempted, [task]);
  assert.equal(settled, false);
  assert.deepEqual(reports.map(report => report.status), ['running']);
  assert.equal(reports[0].level, 'error');
  assert.match(reports[0].content, /credential_release_unconfirmed/);
  assert.deepEqual(messages.filter(message => message.type === 'task_progress'), []);
});
