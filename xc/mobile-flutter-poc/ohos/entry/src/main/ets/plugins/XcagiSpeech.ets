import { abilityAccessCtrl, common } from '@kit.AbilityKit';
import { speechRecognizer } from '@kit.CoreSpeechKit';
import { MethodCall, MethodCallHandler, MethodChannel, MethodResult } from '@ohos/flutter_ohos';

interface SpeechWords {
  recognizedWords: string;
  confidence: number;
}

interface SpeechResult {
  alternates: SpeechWords[];
  resultType: number;
}

interface SpeechError {
  errorMsg: string;
  permanent: boolean;
}

interface RecognizerOptions {
  enablePartialResult: boolean;
}

// OHOS endpoint of the pinned speech_to_text method channel. No audio leaves the device.
export default class XcagiSpeech implements MethodCallHandler {
  private context: common.UIAbilityContext;
  private channel: MethodChannel;
  private engine?: speechRecognizer.SpeechRecognitionEngine;
  private initializing?: Promise<boolean>;
  private foreground = true;
  private closed = false;
  private sequence = 0;
  private session = '';
  private finalReceived = false;

  constructor(context: common.UIAbilityContext, channel: MethodChannel) {
    this.context = context;
    this.channel = channel;
    channel.setMethodCallHandler(this);
  }

  private hasMicrophone(): boolean {
    return abilityAccessCtrl.createAtManager().checkAccessTokenSync(
      this.context.applicationInfo.accessTokenId, 'ohos.permission.MICROPHONE',
    ) === abilityAccessCtrl.GrantStatus.PERMISSION_GRANTED;
  }

  private async prepare(): Promise<boolean> {
    if (this.closed || !this.foreground || !canIUse('SystemCapability.AI.SpeechRecognizer')) return false;
    if (!this.hasMicrophone()) {
      const permission = await abilityAccessCtrl.createAtManager().requestPermissionsFromUser(
        this.context, ['ohos.permission.MICROPHONE'],
      );
      if (permission.authResults[0] !== abilityAccessCtrl.GrantStatus.PERMISSION_GRANTED) return false;
    }
    if (this.closed || !this.foreground) return false;
    if (this.engine !== undefined) return true;
    const engine = await speechRecognizer.createEngine({ language: 'zh-CN', online: 1 });
    if (this.closed || !this.foreground) {
      engine.shutdown();
      return false;
    }
    try {
      engine.setListener({
        onStart: (id: string, _message: string) => {
          if (id === this.session) this.channel.invokeMethod('notifyStatus', 'listening');
        },
        onEvent: (_id: string, _code: number, _message: string) => {},
        onResult: (id: string, event: speechRecognizer.SpeechRecognitionResult) => {
          if (id !== this.session || this.finalReceived || !event.result.trim()) return;
          this.finalReceived = event.isFinal || event.isLast;
          const payload: SpeechResult = {
            alternates: [{ recognizedWords: event.result, confidence: -1.0 }],
            resultType: this.finalReceived ? 2 : 0,
          };
          this.channel.invokeMethod('textRecognition', JSON.stringify(payload));
        },
        onComplete: (id: string, _message: string) => {
          if (id !== this.session) return;
          this.session = '';
          this.channel.invokeMethod('notifyStatus', 'notListening');
          this.channel.invokeMethod('notifyStatus', this.finalReceived ? 'done' : 'doneNoResult');
        },
        onError: (id: string, _code: number, _message: string) => {
          if (id !== this.session) return;
          this.session = '';
          this.reportError();
        },
      });
    } catch (_) {
      engine.shutdown();
      return false;
    }
    this.engine = engine;
    return true;
  }

  private reportError(): void {
    const error: SpeechError = { errorMsg: 'error_recognizer_unavailable', permanent: true };
    this.channel.invokeMethod('notifyError', JSON.stringify(error));
    this.channel.invokeMethod('notifyStatus', 'notListening');
  }

  private cancel(): void {
    const id = this.session;
    this.session = '';
    if (id) this.engine?.cancel(id);
  }

  onMethodCall(call: MethodCall, reply: MethodResult): void {
    try {
      switch (call.method) {
        case 'initialize':
          if (!this.initializing) {
            this.initializing = this.prepare().catch(() => false).finally(() => { this.initializing = undefined; });
          }
          this.initializing.then((ready: boolean) => reply.success(ready));
          return;
        case 'has_permission':
          reply.success(this.hasMicrophone());
          return;
        case 'locales':
          reply.success(this.engine !== undefined ? ['zh-CN:普通话'] : []);
          return;
        case 'listen': {
          const locale: ESObject = call.argument('localeId');
          if (this.closed || !this.foreground || this.session || !this.engine || !this.hasMicrophone() ||
              (typeof locale === 'string' && !/^zh(?:[-_]CN)?$/i.test(locale as string))) {
            reply.error('speech_unavailable', '无法启动普通话识别，请检查系统语音和麦克风权限', null);
            return;
          }
          this.session = 'xcagi_' + (++this.sequence).toString();
          this.finalReceived = false;
          try {
            const options: RecognizerOptions = { enablePartialResult: call.argument('partialResults') !== false };
            this.engine.startListening({
              sessionId: this.session,
              audioInfo: { audioType: 'pcm', sampleRate: 16000, sampleBit: 16, soundChannel: 1 },
              extraParams: { recognitionMode: 0, recognizerOption: options },
            });
          } catch (_) {
            this.session = '';
            reply.error('speech_unavailable', '系统语音识别暂不可用', null);
            return;
          }
          reply.success(true);
          return;
        }
        case 'stop':
          if (this.session && !this.finalReceived) this.engine?.finish(this.session);
          reply.success(null);
          return;
        case 'cancel':
          this.cancel();
          reply.success(null);
          return;
        default:
          reply.notImplemented();
      }
    } catch (_) {
      reply.error('speech_unavailable', '系统语音识别暂不可用', null);
    }
  }

  setForeground(value: boolean): void {
    this.foreground = value;
    if (!value && this.session) {
      try { this.cancel(); } catch (_) { /* The system may already have stopped recording. */ }
      this.reportError();
    }
  }

  close(): void {
    this.closed = true;
    this.channel.setMethodCallHandler(null);
    try { this.cancel(); } catch (_) { /* No active capture. */ }
    try { this.engine?.shutdown(); } catch (_) { /* Already released. */ }
    this.engine = undefined;
  }
}
