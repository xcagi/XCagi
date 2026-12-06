// node --experimental-vm-modules --test ohos/test/entry_ability.test.mjs
// Run the actual ArkTS glue with platform boundary doubles and real filesystem paths.
// The HAP build separately checks the SDK types; system UI still needs device acceptance.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createContext, SourceTextModule, SyntheticModule } from 'node:vm';

const source = fs.readFileSync(new URL('../entry/src/main/ets/entryability/EntryAbility.ets', import.meta.url), 'utf8');

async function runner(t, show = async () => {}, auth = {}, speech = {}) {
  const cacheDir = fs.mkdtempSync(path.join(os.tmpdir(), 'xcagi-harmony-'));
  t.after(() => fs.rmSync(cacheDir, { recursive: true, force: true }));
  const channels = new Map();
  const shares = [];
  const plugins = [];
  const lifecycle = [];
  const engine = {
    getDartExecutor: () => ({ getBinaryMessenger: () => ({}) }),
    getPlugins: () => ({ add: plugin => plugins.push(plugin) }),
  };
  class FlutterAbility {
    context = { cacheDir, applicationInfo: { accessTokenId: 12 } };
    onForeground() {}
    onBackground() {}
    onCreate(want, params) { lifecycle.push(['create', want, params]); this.configureFlutterEngine(engine); }
    onNewWant(want, params) { lifecycle.push(['want', want, params]); }
    configureFlutterEngine() {}
    cleanUpFlutterEngine() { lifecycle.push(['cleanup']); }
  }
  class MethodChannel {
    outgoing = [];
    constructor(_messenger, name) { channels.set(name, this); }
    setMethodCallHandler(handler) { this.handler = handler; }
    invokeMethod(method, argument) { this.outgoing.push({ method, argument }); }
  }
  class ShareController {
    constructor(data) { this.data = data; }
    async show(context, options) { shares.push({ data: this.data, context, options }); await show(); }
  }
  const modules = {
    '@kit.AbilityKit': { AbilityConstant: {}, Want: {}, common: {}, abilityAccessCtrl: {
      GrantStatus: { PERMISSION_GRANTED: 0 },
      createAtManager: () => speech.permissions,
    } },
    '@kit.CoreSpeechKit': { speechRecognizer: { createEngine: speech.createEngine } },
    '@kit.ArkTS': { url: { URL: { parseURL: value => new URL(value) } } },
    '@kit.CoreFileKit': { fileIo: { lstatSync: fs.lstatSync }, fileUri: { getUriFromPath: value => pathToFileURL(value).href } },
    '@kit.ArkData': { uniformTypeDescriptor: {
      UniformDataType: { FILE: 'general.file' },
      getUniformDataTypeByFilenameExtension: extension => `file${extension}`,
    } },
    '@kit.CryptoArchitectureKit': { cryptoFramework: { createRandom: () => ({
      generateRandomSync: n => ({ data: new Uint8Array(n) }),
    }) } },
    '@kit.UserAuthenticationKit': { userAuth: {
      UserAuthType: { PIN: 1, FACE: 2, FINGERPRINT: 4 }, AuthTrustLevel: { ATL3: 3 },
      UserAuthResultCode: { SUCCESS: 12500000 }, ...auth,
    } },
    '@kit.ShareKit': { systemShare: {
      SharedData: class { constructor(record) { this.record = record; } },
      ShareController, SharePreviewMode: { DETAIL: 1 }, SelectionMode: { SINGLE: 0 },
    } },
    '@ohos/flutter_ohos': { FlutterAbility, FlutterEngine: class {}, MethodChannel, MethodCall: class {}, MethodCallHandler: {}, MethodResult: {} },
    '../plugins/GeneratedPluginRegistrant': { GeneratedPluginRegistrant: { registerWith: () => plugins.push('generated') } },
    '../plugins/XcagiPlatformPlugin': { default: class PlatformPlugin {} },
    '../plugins/XcagiScanPlugin': { default: class ScanPlugin {} },
  };
  const context = createContext({ console, canIUse: capability =>
    capability === 'SystemCapability.AI.SpeechRecognizer' && speech.supported !== false });
  const module = new SourceTextModule(stripTypeScriptTypes(source), { context });
  await module.link(specifier => {
    if (specifier === '../plugins/XcagiSpeech') {
      const speechSource = fs.readFileSync(new URL('../entry/src/main/ets/plugins/XcagiSpeech.ets', import.meta.url), 'utf8');
      return new SourceTextModule(stripTypeScriptTypes(speechSource), { context, identifier: specifier });
    }
    const exports = modules[specifier];
    assert.ok(exports, `Unexpected platform import: ${specifier}`);
    return new SyntheticModule(Object.keys(exports), function () {
      for (const [name, value] of Object.entries(exports)) this.setExport(name, value);
    }, { context });
  });
  await module.evaluate();
  const ability = new module.namespace.default();
  function call(channel, method, args = {}) {
    return new Promise((resolve, reject) => {
      const handler = channels.get(channel)?.handler;
      if (!handler) { reject(new Error(`MissingPluginException: ${channel}`)); return; }
      handler.onMethodCall({ method, argument: name => args[name] }, {
        success: resolve,
        error: (code, message) => reject(Object.assign(new Error(message), { code })),
        notImplemented: () => reject(Object.assign(new Error('not implemented'), { code: 'not_implemented' })),
      });
    });
  }
  const root = path.join(cacheDir, 'workspace_exports');
  const directory = path.join(root, 'export-example');
  fs.mkdirSync(directory, { recursive: true });
  const file = path.join(directory, '材料 清单.xlsx');
  fs.writeFileSync(file, 'exported bytes');
  return { ability, engine, call, channels, shares, plugins, lifecycle, cacheDir, root, directory, file };
}

test('export opens the system share panel for the exact local file and waits for it', async t => {
  let opened;
  const panel = new Promise(resolve => { opened = resolve; });
  const r = await runner(t, () => panel);
  r.ability.onCreate({}, {});
  let done = false;
  const pending = r.call('xcagi/workspace_files', 'share', { path: r.file }).then(() => { done = true; });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(done, false);
  assert.equal(r.shares.length, 1);
  assert.equal(fileURLToPath(r.shares[0].data.record.uri), r.file);
  assert.equal(r.shares[0].data.record.utd, 'file.xlsx');
  assert.equal(r.shares[0].data.record.title, '材料 清单.xlsx');
  assert.equal(r.shares[0].context, r.ability.context);
  opened();
  await pending;
  assert.equal(done, true);
  assert.equal(r.plugins.length, 3); // Generated plugins, HUKS/session storage and scanning remain registered.
});

test('export never reports success when the system share panel fails', async t => {
  const r = await runner(t, async () => { throw new Error('UI unavailable'); });
  r.ability.onCreate({}, {});
  await assert.rejects(r.call('xcagi/workspace_files', 'share', { path: r.file }), { code: 'file_export' });
});

test('export refuses non-export files, traversal, symlinks, directories and missing files', async t => {
  const r = await runner(t);
  r.ability.onCreate({}, {});
  const secret = path.join(r.cacheDir, 'xcagi_session.json');
  fs.writeFileSync(secret, 'must not be shared');
  const link = path.join(r.directory, 'secret.xlsx');
  fs.symlinkSync(secret, link);
  const linkedDirectory = path.join(r.root, 'linked');
  fs.symlinkSync(r.cacheDir, linkedDirectory);
  for (const file of [undefined, 42, secret, r.directory, r.root + '-other/a.xlsx',
    r.root + '/../xcagi_session.json', link, linkedDirectory + '/xcagi_session.json',
    r.directory + '/missing.xlsx', r.directory + '/..//export-example/材料 清单.xlsx']) {
    await assert.rejects(r.call('xcagi/workspace_files', 'share', { path: file }), { code: 'file_export' });
  }
  assert.equal(r.shares.length, 0);
});

test('cold start consumes payment URI once, and a warm return reaches the existing route stream', async t => {
  const r = await runner(t);
  const initial = { uri: 'xcagi://payment/complete?order_id=A%2FB' };
  r.ability.onCreate(initial, {});
  assert.equal(await r.call('xcagi/deep_link', 'getInitialRoute'), 'payment/complete?order_id=A%2FB');
  assert.equal(await r.call('xcagi/deep_link', 'getInitialRoute'), null);
  const warm = { uri: 'xcagi://payment/complete?order_id=C' };
  r.ability.onNewWant(warm, {});
  const sent = r.channels.get('xcagi/deep_link').outgoing;
  assert.equal(sent.length, 1);
  assert.equal(sent[0].method, 'onRoute');
  assert.equal(sent[0].argument, 'payment/complete?order_id=C');
  assert.deepEqual(r.lifecycle.map(event => event[0]), ['create', 'want']);
});

test('a new URI received before Dart subscribes remains available to the initial route call', async t => {
  const r = await runner(t);
  r.ability.onCreate({}, {});
  r.ability.onNewWant({ uri: 'xcagi://payment/complete' }, {});
  assert.equal(r.channels.get('xcagi/deep_link').outgoing.length, 0);
  assert.equal(await r.call('xcagi/deep_link', 'getInitialRoute'), 'payment/complete');
  assert.equal(await r.call('xcagi/deep_link', 'getInitialRoute'), null);
});

test('foreign, malformed and credential-bearing links never become app routes', async t => {
  const r = await runner(t);
  r.ability.onCreate({}, {});
  await r.call('xcagi/deep_link', 'getInitialRoute');
  for (const uri of ['', 'invalid', 'https://attacker.example/payment/complete',
    'xcagi-evil://payment/complete', 'xcagi://user:secret@payment/complete',
    'xcagi://payment:1234/complete', 'xcagi:///payment/complete']) r.ability.onNewWant({ uri }, {});
  assert.equal(r.channels.get('xcagi/deep_link').outgoing.length, 0);
  assert.equal(await r.call('xcagi/deep_link', 'getInitialRoute'), null);
});

test('engine cleanup unregisters both channels, and unknown methods remain unsupported', async t => {
  const r = await runner(t);
  r.ability.onCreate({}, {});
  for (const channel of ['xcagi/workspace_files', 'xcagi/deep_link']) {
    await assert.rejects(r.call(channel, 'unrecognized'), { code: 'not_implemented' });
  }
  r.ability.cleanUpFlutterEngine(r.engine);
  assert.equal(r.channels.get('xcagi/workspace_files').handler, null);
  assert.equal(r.channels.get('xcagi/deep_link').handler, null);
  assert.equal(r.lifecycle.at(-1)[0], 'cleanup');
});

test('the exported singleton ability accepts the payment-return scheme', () => {
  const manifest = JSON.parse(fs.readFileSync(new URL('../entry/src/main/module.json5', import.meta.url), 'utf8'));
  const ability = manifest.module.abilities.find(item => item.name === 'EntryAbility');
  assert.equal(ability.exported, true);
  assert.equal(ability.launchType, 'singleton');
  assert.ok(ability.skills.some(skill => skill.actions.includes('ohos.want.action.viewData') &&
    skill.entities.includes('entity.system.browsable') && skill.uris?.some(uri => uri.scheme === 'xcagi')));
});

test('device unlock checks available credentials, waits for the system and rejects canceled prompts', async t => {
  let complete;
  const credentials = [];
  const r = await runner(t, undefined, {
    getAvailableStatus: (type, level) => {
      assert.equal(level, 3);
      if (type !== 1) throw new Error('not enrolled');
    },
    getUserAuthInstance: (options) => {
      credentials.push(options);
      return {
        on: (_event, listener) => { complete = listener.onResult; },
        off: () => {}, start: () => {}, cancel: () => {},
      };
    },
  });
  r.ability.onCreate({}, {});
  const invoke = method => r.call('xcagi/biometric', method);
  assert.equal(await invoke('canAuthenticate'), true);
  const canceled = invoke('authenticate');
  const stale = complete;
  assert.equal(await invoke('authenticate'), false);
  complete({ result: 12500003 });
  assert.equal(await canceled, false);
  const verified = invoke('authenticate');
  stale({ result: 12500000 });
  complete({ result: 12500000 });
  assert.equal(await verified, true);
  assert.deepEqual(Array.from(credentials[0].authType), [1]);
  assert.equal(credentials[0].challenge.length, 32);
  const detached = invoke('authenticate');
  r.ability.cleanUpFlutterEngine(r.engine);
  assert.equal(await detached, false);
  assert.equal(r.channels.get('xcagi/biometric').handler, null);
});

test('unconfigured device cannot authenticate', async t => {
  const r = await runner(t, undefined, { getAvailableStatus: () => { throw new Error('not enrolled'); } });
  r.ability.onCreate({}, {});
  assert.equal(await r.call('xcagi/biometric', 'canAuthenticate'), false);
  assert.equal(await r.call('xcagi/biometric', 'authenticate'), false);
});

function speechFixture(granted = true) {
  const ops = [];
  let listener;
  let lastId;
  const permissions = {
    checkAccessTokenSync: () => granted ? 0 : -1,
    requestPermissionsFromUser: async (_context, values) => {
      ops.push(['permission', ...values]);
      return { authResults: [granted ? 0 : -1] };
    },
  };
  const engine = {
    setListener: fn => { listener = fn; },
    startListening: params => {
      lastId = params.sessionId;
      ops.push(['start', lastId, params.extraParams.recognitionMode, params.audioInfo.sampleRate]);
      listener.onStart(lastId, '');
    },
    cancel: id => ops.push(['cancel', id]),
    finish: id => ops.push(['finish', id]),
    shutdown: () => ops.push(['shutdown']),
  };
  return {
    ops, engine,
    get listener() { return listener; }, get lastId() { return lastId; },
    setGranted(value) { granted = value; },
    sdk: { permissions, createEngine: async params => {
      ops.push(['engine', params.language, params.online]);
      return engine;
    } },
  };
}

const speechChannel = 'plugin.csdcorp.com/speech_to_text';

test('system recognizer returns interim and final Mandarin and releases the microphone', async t => {
  const f = speechFixture();
  const r = await runner(t, undefined, {}, f.sdk);
  r.ability.onCreate({}, {});
  const call = (method, args) => r.call(speechChannel, method, args);
  const events = r.channels.get(speechChannel).outgoing;
  assert.equal(await call('initialize'), true);
  assert.equal(await call('initialize'), true);
  assert.equal(f.ops.filter(op => op[0] === 'engine').length, 1);
  assert.deepEqual(f.ops[0], ['engine', 'zh-CN', 1]);
  assert.equal(await call('listen', { localeId: 'zh_CN', partialResults: true }), true);
  const first = f.lastId;
  assert.deepEqual(f.ops.at(-1), ['start', first, 0, 16000]);
  await assert.rejects(call('listen'), { code: 'speech_unavailable' });
  f.listener.onResult(first, { result: '今日', isFinal: false, isLast: false });
  await call('stop');
  assert.deepEqual(f.ops.at(-1), ['finish', first]);
  f.listener.onResult(first, { result: '今日订单', isFinal: true, isLast: true });
  f.listener.onComplete(first, '');
  const words = events.filter(e => e.method === 'textRecognition').map(e => JSON.parse(e.argument));
  assert.deepEqual(words.map(w => [w.alternates[0].recognizedWords, w.resultType]), [['今日', 0], ['今日订单', 2]]);
  assert.equal(events.at(-1).argument, 'done');
  await call('listen');
  await call('cancel');
  const after = events.length;
  f.listener.onResult(f.lastId, { result: '迟到的文字', isFinal: true, isLast: true });
  assert.equal(events.length, after);
  await call('listen');
  r.ability.onBackground();
  assert.deepEqual(f.ops.at(-1), ['cancel', f.lastId]);
  await assert.rejects(call('listen'), { code: 'speech_unavailable' });
  r.ability.onForeground();
  await call('listen');
  r.ability.cleanUpFlutterEngine(r.engine);
  assert.deepEqual(f.ops.at(-1), ['shutdown']);
  assert.equal(r.channels.get(speechChannel).handler, null);
});

test('permission denial, revoked access and unsupported languages never start recording', async t => {
  const f = speechFixture(false);
  const r = await runner(t, undefined, {}, f.sdk);
  r.ability.onCreate({}, {});
  assert.equal(await r.call(speechChannel, 'initialize'), false);
  assert.deepEqual(f.ops, [['permission', 'ohos.permission.MICROPHONE']]);
  f.setGranted(true);
  assert.equal(await r.call(speechChannel, 'initialize'), true);
  await assert.rejects(r.call(speechChannel, 'listen', { localeId: 'en_US' }), { code: 'speech_unavailable' });
  f.setGranted(false);
  await assert.rejects(r.call(speechChannel, 'listen'), { code: 'speech_unavailable' });
  assert.equal(f.ops.some(op => op[0] === 'start'), false);
});

test('recognizer setup and capture can retry after system failures', async t => {
  const f = speechFixture();
  const r = await runner(t, undefined, {}, f.sdk);
  r.ability.onCreate({}, {});
  const setListener = f.engine.setListener;
  f.engine.setListener = () => { throw new Error('listener unavailable'); };
  assert.equal(await r.call(speechChannel, 'initialize'), false);
  assert.deepEqual(f.ops.at(-1), ['shutdown']);
  f.engine.setListener = setListener;
  assert.equal(await r.call(speechChannel, 'initialize'), true);
  const startListening = f.engine.startListening;
  f.engine.startListening = () => { throw new Error('microphone busy'); };
  await assert.rejects(r.call(speechChannel, 'listen'), { code: 'speech_unavailable' });
  f.engine.startListening = startListening;
  assert.equal(await r.call(speechChannel, 'listen'), true);
});

test('a detached engine is released even if initialization finishes late', async t => {
  const f = speechFixture();
  let resolveEngine;
  const pending = new Promise(resolve => { resolveEngine = resolve; });
  const r = await runner(t, undefined, {}, { ...f.sdk, createEngine: () => pending });
  r.ability.onCreate({}, {});
  const init = r.call(speechChannel, 'initialize');
  r.ability.cleanUpFlutterEngine(r.engine);
  resolveEngine(f.engine);
  assert.equal(await init, false);
  assert.deepEqual(f.ops, [['shutdown']]);
});

test('devices without the offline recognition kit skip the microphone permission request', async t => {
  const f = speechFixture(false);
  const r = await runner(t, undefined, {}, { ...f.sdk, supported: false });
  r.ability.onCreate({}, {});
  assert.equal(await r.call(speechChannel, 'initialize'), false);
  assert.deepEqual(f.ops, []);
});
