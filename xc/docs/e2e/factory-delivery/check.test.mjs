import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const checker = fileURLToPath(new URL('./check.mjs', import.meta.url));
const fixtureBytes = readFileSync(new URL('./fixture.json', import.meta.url));
const fixture = JSON.parse(fixtureBytes);
const digest = bytes => createHash('sha256').update(bytes).digest('hex');

function runReceipt(t, change = () => {}, changeEvidence = bytes => bytes) {
  const directory = mkdtempSync(join(tmpdir(), 'xcagi-factory-receipt-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  // Synthetic observations test the receipt contract, not a real ERP result.
  const evidence = JSON.stringify({
    synthetic: true,
    trials: Array.from({ length: fixture.repeats }, (_, n) => ({
      run_id: `synthetic-run-${n + 1}`,
      cases: fixture.cases.map(item => item.id),
    })),
  });
  const receipt = {
    schema: fixture.schema,
    product: 'SYNTHETIC', version: 'test', environment: 'isolated CLI',
    scope: 'synthetic receipt validation only', operator: 'test operator',
    reviewer: 'test reviewer', artifact_identity: 'synthetic-only',
    fixture_sha256: digest(fixtureBytes),
    started_at: '2026-12-09T00:00:00Z', completed_at: '2026-12-09T00:00:01Z',
    records: fixture.cases.flatMap(item => Array.from({ length: fixture.repeats }, (_, n) => ({
      id: item.id, repeat: n + 1, status: 'PASS', observed: { ...item.expected },
      run_id: `synthetic-run-${n + 1}`,
      artifacts: [{ path: 'aggregate.json', sha256: digest(evidence) }],
      elapsed_ms: 1, human_actions: 0, manual_corrections: 0,
    }))),
  };
  change(receipt);
  writeFileSync(join(directory, 'aggregate.json'), changeEvidence(evidence));
  const path = join(directory, 'receipt.json');
  writeFileSync(path, JSON.stringify(receipt));
  const result = spawnSync(process.execPath, [checker, path], { encoding: 'utf8' });
  assert.ifError(result.error);
  assert.equal(result.signal, null, result.stderr);
  return { code: result.status, report: JSON.parse(result.stdout) };
}

test('distinct trials may share a run across cases and a real aggregate evidence file', t => {
  const result = runReceipt(t);
  assert.equal(result.code, 0);
  assert.equal(result.report.verdict, 'RECEIPT_CONSISTENT');
  assert.equal(result.report.records, 102);
  assert.equal(result.report.official_score, null);
});

test('changing repeat numbers cannot count one case execution three times', t => {
  const result = runReceipt(t, receipt => {
    for (const row of receipt.records.filter(row => row.id === 'F01')) {
      row.run_id = 'synthetic-run-1';
    }
  });
  assert.equal(result.code, 1);
  assert.equal(result.report.verdict, 'INVALID');
  assert.deepEqual(result.report.errors, ['reused run_id F01/2', 'reused run_id F01/3']);
});

test('all 102 records cannot reuse one execution identity', t => {
  const result = runReceipt(t, receipt => {
    for (const row of receipt.records) row.run_id = 'synthetic-run-1';
  });
  assert.equal(result.code, 1);
  assert.equal(result.report.verdict, 'INVALID');
  assert.equal(result.report.errors.length, fixture.cases.length * (fixture.repeats - 1));
});

test('surrounding whitespace does not create an independent execution identity', t => {
  const result = runReceipt(t, receipt => {
    receipt.records.find(row => row.id === 'F01' && row.repeat === 2).run_id = ' \tsynthetic-run-1\n';
  });
  assert.equal(result.code, 1);
  assert.deepEqual(result.report.errors, ['reused run_id F01/2']);
});

test('missing identities remain invalid', t => {
  const result = runReceipt(t, receipt => { receipt.records[0].run_id = ' '; });
  assert.equal(result.code, 1);
  assert.deepEqual(result.report.errors, ['missing run_id F01/1']);
});

test('distinct identities do not bypass actual evidence digest verification', t => {
  const result = runReceipt(t, () => {}, bytes => bytes + '\nchanged');
  assert.equal(result.code, 1);
  assert.equal(result.report.verdict, 'INVALID');
  assert.equal(result.report.errors.length, 102);
  assert.ok(result.report.errors.every(error => error.startsWith('invalid evidence ')));
});

test('blocked trials retain their original incomplete verdict', t => {
  const result = runReceipt(t, receipt => {
    receipt.records[0] = { id: 'F01', repeat: 1, status: 'BLOCKED', reason: 'not executed' };
  });
  assert.equal(result.code, 1);
  assert.equal(result.report.verdict, 'INCOMPLETE');
  assert.deepEqual(result.report.unknown, ['F01/1']);
});
