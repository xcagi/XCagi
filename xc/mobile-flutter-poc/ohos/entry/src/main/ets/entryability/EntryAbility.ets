import { AbilityConstant, Want, common } from '@kit.AbilityKit';
import { uniformTypeDescriptor } from '@kit.ArkData';
import { url } from '@kit.ArkTS';
import { fileIo, fileUri } from '@kit.CoreFileKit';
import { cryptoFramework } from '@kit.CryptoArchitectureKit';
import { userAuth } from '@kit.UserAuthenticationKit';
import { systemShare } from '@kit.ShareKit';
import { FlutterAbility, FlutterEngine, MethodCall, MethodCallHandler, MethodChannel, MethodResult } from '@ohos/flutter_ohos';
import { GeneratedPluginRegistrant } from '../plugins/GeneratedPluginRegistrant';
import XcagiPlatformPlugin from '../plugins/XcagiPlatformPlugin';
import XcagiScanPlugin from '../plugins/XcagiScanPlugin';
import XcagiSpeech from '../plugins/XcagiSpeech';

class DeviceAuthentication implements MethodCallHandler {
  private context: common.UIAbilityContext;
  private prompt?: userAuth.UserAuthInstance;
  private reply?: MethodResult;

  constructor(context: common.UIAbilityContext) {
    this.context = context;
  }

  private available(): userAuth.UserAuthType[] {
    const types: userAuth.UserAuthType[] = [];
    for (const type of [userAuth.UserAuthType.PIN, userAuth.UserAuthType.FINGERPRINT, userAuth.UserAuthType.FACE]) {
      try {
        userAuth.getAvailableStatus(type, userAuth.AuthTrustLevel.ATL3);
        types.push(type);
      } catch (_) {
        // No sufficiently strong enrolled credential of this type.
      }
    }
    return types;
  }

  onMethodCall(call: MethodCall, result: MethodResult): void {
    if (call.method === 'canAuthenticate') {
      result.success(this.available().length > 0);
    } else if (call.method === 'authenticate') {
      const types = this.available();
      if (this.prompt !== undefined || types.length === 0) {
        result.success(false);
        return;
      }
      this.reply = result;
      try {
        const prompt = userAuth.getUserAuthInstance({
          challenge: cryptoFramework.createRandom().generateRandomSync(32).data,
          authType: types,
          authTrustLevel: userAuth.AuthTrustLevel.ATL3,
        }, { title: '验证身份以解锁 XCAGI' });
        this.prompt = prompt;
        prompt.on('result', {
          onResult: (event: userAuth.UserAuthResult) => {
            if (this.prompt === prompt) this.complete(event.result === userAuth.UserAuthResultCode.SUCCESS);
          },
        });
        prompt.start();
      } catch (_) {
        this.complete(false);
      }
    } else if (call.method === 'finishApp') {
      this.context.terminateSelf().then(() => result.success(null))
        .catch(() => result.error('biometric', '无法关闭应用', null));
    } else {
      result.notImplemented();
    }
  }

  private complete(ok: boolean): void {
    const prompt = this.prompt;
    const reply = this.reply;
    this.prompt = undefined;
    this.reply = undefined;
    try { prompt?.off('result'); } catch (_) { /* Already released by the system. */ }
    reply?.success(ok);
  }

  close(): void {
    const prompt = this.prompt;
    this.complete(false);
    try { prompt?.cancel(); } catch (_) { /* No active system prompt. */ }
  }
}

class WorkspaceFiles implements MethodCallHandler {
  private readonly context: common.UIAbilityContext;

  constructor(context: common.UIAbilityContext) {
    this.context = context;
  }

  onMethodCall(call: MethodCall, result: MethodResult): void {
    if (call.method !== 'share') {
      result.notImplemented();
      return;
    }
    this.share(call, result);
  }

  private async share(call: MethodCall, result: MethodResult): Promise<void> {
    try {
      const value: ESObject = call.argument('path');
      if (typeof value !== 'string') throw new Error('Invalid export path');
      const path = value as string;
      const root = this.context.cacheDir + '/workspace_exports';
      if (!path.startsWith(root + '/') || /[\0\r\n\\]/.test(path) || !fileIo.lstatSync(root).isDirectory()) {
        throw new Error('File is outside the export directory');
      }
      const parts = path.slice(root.length + 1).split('/');
      let checked = root;
      // lstat refuses symlinks at every level; dot segments must not escape the root.
      for (let index = 0; index < parts.length; index++) {
        const part = parts[index];
        if (part.length === 0 || part === '.' || part === '..') throw new Error('Invalid export path');
        checked += '/' + part;
        const stat = fileIo.lstatSync(checked);
        if (index === parts.length - 1 ? !stat.isFile() : !stat.isDirectory()) {
          throw new Error('Export file is unavailable');
        }
      }
      const name = parts[parts.length - 1];
      const dot = name.lastIndexOf('.');
      const type = dot > 0 && dot < name.length - 1 ?
        uniformTypeDescriptor.getUniformDataTypeByFilenameExtension(name.slice(dot).toLowerCase()) :
        uniformTypeDescriptor.UniformDataType.FILE;
      const data = new systemShare.SharedData({
        utd: type,
        uri: fileUri.getUriFromPath(path),
        title: name,
      });
      await new systemShare.ShareController(data).show(this.context, {
        previewMode: systemShare.SharePreviewMode.DETAIL,
        selectionMode: systemShare.SelectionMode.SINGLE,
      });
      result.success(null);
    } catch (error) {
      result.error('file_export', '无法打开文件分享，请重试', null);
    }
  }
}

export default class EntryAbility extends FlutterAbility implements MethodCallHandler {
  private deepLinkChannel?: MethodChannel;
  private workspaceChannel?: MethodChannel;
  private biometricChannel?: MethodChannel;
  private deviceAuth?: DeviceAuthentication;
  private pendingRoute?: string;
  private routesReady = false;
  private speech?: XcagiSpeech;

  onCreate(want: Want, launchParam: AbilityConstant.LaunchParam): void {
    this.pendingRoute = this.routeFromWant(want);
    super.onCreate(want, launchParam);
  }

  onNewWant(want: Want, launchParam: AbilityConstant.LaunchParam): void {
    super.onNewWant(want, launchParam);
    const route = this.routeFromWant(want);
    if (route === undefined) return;
    if (this.deepLinkChannel !== undefined && this.routesReady) {
      this.deepLinkChannel.invokeMethod('onRoute', route);
    } else {
      this.pendingRoute = route;
    }
  }

  onForeground(): void {
    super.onForeground();
    this.speech?.setForeground(true);
  }

  onBackground(): void {
    this.speech?.setForeground(false);
    super.onBackground();
  }

  configureFlutterEngine(flutterEngine: FlutterEngine): void {
    super.configureFlutterEngine(flutterEngine)
    GeneratedPluginRegistrant.registerWith(flutterEngine)
    flutterEngine.getPlugins()?.add(new XcagiPlatformPlugin())
    flutterEngine.getPlugins()?.add(new XcagiScanPlugin(this.context))
    const messenger = flutterEngine.getDartExecutor().getBinaryMessenger();
    this.speech = new XcagiSpeech(this.context, new MethodChannel(messenger, 'plugin.csdcorp.com/speech_to_text'));
    this.deviceAuth = new DeviceAuthentication(this.context);
    this.biometricChannel = new MethodChannel(messenger, 'xcagi/biometric');
    this.biometricChannel.setMethodCallHandler(this.deviceAuth);
    this.workspaceChannel = new MethodChannel(messenger, 'xcagi/workspace_files');
    this.workspaceChannel.setMethodCallHandler(new WorkspaceFiles(this.context));
    this.deepLinkChannel = new MethodChannel(messenger, 'xcagi/deep_link');
    this.deepLinkChannel.setMethodCallHandler(this);
  }

  cleanUpFlutterEngine(flutterEngine: FlutterEngine): void {
    this.speech?.close();
    this.speech = undefined;
    this.deviceAuth?.close();
    this.deviceAuth = undefined;
    this.biometricChannel?.setMethodCallHandler(null);
    this.biometricChannel = undefined;
    this.workspaceChannel?.setMethodCallHandler(null);
    this.deepLinkChannel?.setMethodCallHandler(null);
    this.workspaceChannel = undefined;
    this.deepLinkChannel = undefined;
    this.routesReady = false;
    this.pendingRoute = undefined;
    super.cleanUpFlutterEngine(flutterEngine);
  }

  onMethodCall(call: MethodCall, result: MethodResult): void {
    if (call.method !== 'getInitialRoute') {
      result.notImplemented();
      return;
    }
    const route = this.pendingRoute;
    this.pendingRoute = undefined;
    // MobileDeepLinkBridge subscribes to onRoute before requesting the initial route.
    this.routesReady = true;
    result.success(route ?? null);
  }

  private routeFromWant(want: Want): string | undefined {
    if (!want.uri) return undefined;
    try {
      const parsed = url.URL.parseURL(want.uri);
      if (parsed.protocol.toLowerCase() !== 'xcagi:' || !parsed.hostname ||
        parsed.username || parsed.password || parsed.port) return undefined;
      return parsed.hostname + parsed.pathname + parsed.search;
    } catch (error) {
      return undefined;
    }
  }
}
