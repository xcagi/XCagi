import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import vm from 'node:vm';
import { parseControlTaskTitle } from './control_receipt_outbox.mjs';
import { controlExecutorDecision, requestedToolName, pausedByOpenCodePolicy } from './e2e_agent_runtime_policy.mjs';

import {
  activeTaskId,
  enqueueByPriority,
  isSelfMaintenanceTask,
} from './para_queue_policy.mjs';

test('self-maintenance tasks move ahead of incident backlog', () => {
  const queue = [];
  enqueueByPriority(queue, { task: { task_id: 'incident', title: 'incident fix' } });
  enqueueByPriority(queue, {
    task: { task_id: 'maintenance-1', title: 'MODstore self-maintenance improvement' },
  });
  enqueueByPriority(queue, {
    task: { task_id: 'maintenance-2', title: 'second self-maintenance task' },
  });

  assert.equal(isSelfMaintenanceTask(queue[0].task), true);
  assert.deepEqual(
    queue.map((item) => item.task.task_id),
    ['maintenance-1', 'maintenance-2', 'incident'],
  );
});


const CONTROL = `[xcmax:${'a'.repeat(32)}:${'b'.repeat(32)}]`;

test('controlled transport preserves upstream order despite maintenance words', () => {
  const queue = [];
  for (const task of [
    { task_id: 'first', title: 'ordinary legacy incident' },
    { task_id: 'second', title: CONTROL + ' ordinary controlled task' },
    { task_id: 'third', title: CONTROL + ' self-maintenance' },
    { task_id: 'fourth', title: CONTROL + ' neutral', description: 'modstore self-maintenance' },
  ]) assert.equal(enqueueByPriority(queue, { task }), queue);
  assert.deepEqual(queue.map(item => item.task.task_id), ['first', 'second', 'third', 'fourth']);
});

test('legacy maintenance cannot overtake a controlled frame; legacy tail ordering still works', () => {
  const queue = [];
  for (const task of [
    { task_id: 'legacy-first', title: 'incident' },
    { task_id: 'control', title: CONTROL + ' work' },
    { task_id: 'legacy-tail', title: 'incident' },
    { task_id: 'maintenance-1', title: 'self-maintenance' },
    { task_id: 'maintenance-2', description: 'self-maintenance' },
    { task_id: 'control-last', title: CONTROL + ' self-maintenance' },
    { task_id: 'maintenance-3', title: 'self-maintenance' },
  ]) enqueueByPriority(queue, { task });
  assert.deepEqual(queue.map(item => item.task.task_id), [
    'legacy-first', 'control', 'maintenance-1', 'maintenance-2',
    'legacy-tail', 'control-last', 'maintenance-3',
  ]);
});

test('active task claim survives queued work and advances to the next task', () => {
  const queue = [{ task: { task_id: 'next' } }];

  assert.equal(activeTaskId('running', queue), 'running');
  assert.equal(activeTaskId('', queue), 'next');
  assert.equal(activeTaskId('', []), '');
});

test('GitHub worker rejects recovery of a different dispatch on the same Para device', () => {
  const source = readFileSync(new URL('./para_e2e_agent.mjs', import.meta.url), 'utf8');
  const queue = [];
  const controlBindings = [];
  const reportBindings = [];
  const refusals = [];
  const context = vm.createContext({ process: { env: { GITHUB_ACTIONS: 'true', PARA_GITHUB_REQUEST_ID: 'current' } },
    parseControlTaskTitle, controlExecutorDecision, isReportOnlyTask: () => false,
    controlReceipts: { bind: task => controlBindings.push(task) },
    paraReports: { bind: task => reportBindings.push(task) },
    failTask: (_ws, task, reason) => refusals.push([task, reason]),
    agentShutdown: new AbortController(), AbortController, AbortSignal, requestedToolName, pausedByOpenCodePolicy,
    createHash, console: { error: () => {} }, knownSubtasks: new Set(), taskToolName: () => 'codex',
    executionKey: task => task.subtask_id, taskRuns: new Map(), pendingCancellations: new Map(),
    taskQueuesByTool: new Map([['codex', queue]]), enqueueByPriority, publishToolStatus: () => {}, drainToolQueue: () => {},
  });
  vm.runInContext(source.slice(source.indexOf('function acceptTask('), source.indexOf('async function recoverPendingTask(')), context);
  const title = `[xcmax:${createHash('sha256').update('current').digest('hex').slice(0, 32)}:${'a'.repeat(32)}] employee`;
  const stale = { task_id: 'old', subtask_id: 'current', title: CONTROL + ' another dispatch' };
  assert.equal(context.acceptTask(null, stale), false);
  const incomplete = { ...stale, title: title.slice(0, title.lastIndexOf(':') + 1), tool: 'codex' };
  assert.equal(context.acceptTask(null, incomplete), false);
  assert.equal(queue.length, 0);
  assert.equal(context.taskRuns.size, 0);
  assert.deepEqual(controlBindings, []);
  assert.deepEqual(reportBindings, []);
  const task = { task_id: 'original', subtask_id: 'current', title, tool: 'codex' };
  assert.equal(context.acceptTask(null, task), true);
  assert.equal(context.acceptTask(null, task), false);
  assert.equal(queue.length, 1);
  assert.equal(context.taskRuns.get('current').task, task);
  assert.equal(context.taskRuns.get('current').signal.aborted, false);
  assert.deepEqual(controlBindings, [task]);
  assert.deepEqual(reportBindings, [task]);

  context.process.env.PARA_GITHUB_STAGE = 'resume';
  const refused = { ...task, subtask_id: 'resume' };
  assert.equal(context.acceptTask(null, refused), false);
  assert.deepEqual(refusals, [[refused, 'isolated_resume_requires_read_only_verification']]);
  assert.deepEqual(controlBindings, [task, refused]);
  assert.deepEqual(reportBindings, [task, refused]);
  assert.equal(queue.length, 1);

  context.agentShutdown.abort();
  assert.equal(context.acceptTask(null, { ...task, subtask_id: 'shutdown' }), false);
  assert.deepEqual(controlBindings, [task, refused]);
  assert.deepEqual(reportBindings, [task, refused]);
});
