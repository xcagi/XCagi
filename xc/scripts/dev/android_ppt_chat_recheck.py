#!/usr/bin/env python3
"""Opt-in #2585 Android recheck: manual steps + allowlisted diagnostic events.

No root, token reads, screenshots, raw log persistence, network mutations,
message injection or automatic replay. Python 3.9+; Android platform-tools.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

PACKAGE = 'com.xiuci.xcagi.mobile.enterprise'
STEPS = (
    ('login', '确认同一测试账号已正常登录，员工列表可打开'),
    ('open_ppt', '打开 PPT 生成员聊天，检查历史、输入框和恢复入口'),
    ('chat', '仅发送一次无业务数据的测试问候，等待回复'),
    ('ppt', '仅提交一次空白测试演示文稿任务，查看真实回执及产物'),
    ('background', '回到系统桌面，再打开 App，检查同一会话与原回执'),
    ('reconnect', '手动切换 Wi-Fi/移动网络并恢复，核对原任务，勿重发'),
    ('reopen', '如出现撤销提示，从员工列表重新打开；确认旧会话无越权或重复发送'),
)
SCOPE = re.compile(r'XCAGI_CHAT_DIAG event=scope_changed source=(external_reload|external_write|local_write) route=(true|false) identity=(true|false) endpoint=(true|false) generation=(\d{1,10})$')
GEN = re.compile(r'XCAGI_CHAT_DIAG event=generation_advanced generation=(\d{1,10})$')
REVOKE = re.compile(r'XCAGI_CHAT_DIAG event=(revoked_401|revoked_403|revoked_scope)$')
PROGRESS = re.compile(r'XCAGI_CHAT_DIAG event=(send_start|receipt_resume|first_token|reply_discarded_scope|reply_returned|receipt_pending|transport_offline|reply_failed) elapsed_ms=(\d{1,12})$')


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def parse_event(line):
    # Reconstruct an allowlisted record; never persist the original line.
    if 'XCAGI_CHAT_DIAG ' not in line:
        return None
    payload = line[line.find('XCAGI_CHAT_DIAG '):].strip()
    m = SCOPE.fullmatch(payload)
    if m:
        return dict(event='scope_changed', source=m[1], route=m[2]=='true',
                    identity=m[3]=='true', endpoint=m[4]=='true', generation=int(m[5]))
    m = GEN.fullmatch(payload)
    if m:
        return dict(event='generation_advanced', generation=int(m[1]))
    m = REVOKE.fullmatch(payload)
    if m:
        return dict(event=m[1])
    m = PROGRESS.fullmatch(payload)
    if m:
        return dict(event=m[1], elapsed_ms=int(m[2]))
    return None


def adb_call(adb, serial, *args):
    cmd = [adb] + (['-s', serial] if serial else []) + list(args)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    if result.returncode:
        raise RuntimeError('ADB command failed; check device connection/authorization')
    return result.stdout.strip()


def select_device(adb, serial):
    lines = adb_call(adb, '', 'devices').splitlines()[1:]
    online = [p[0] for line in lines if len(p := line.split()) >= 2 and p[1] == 'device']
    if not serial:
        if len(online) != 1:
            raise RuntimeError('Exactly one online device is required, or specify --serial')
        serial = online[0]
    if serial not in online:
        raise RuntimeError('Requested device not online/authorized')
    qemu = [adb_call(adb, serial, 'shell', 'getprop', prop)
            for prop in ('ro.kernel.qemu', 'ro.boot.qemu')]
    if serial.startswith('emulator-') or '1' in qemu:
        raise RuntimeError('Emulator rejected: this is a physical-device recheck')
    return serial


def active_pid(adb, serial, package):
    result = adb_call(adb, serial, 'shell', 'pidof', package).split()
    if len(result) != 1 or not result[0].isdigit():
        raise RuntimeError('Open the target app; expected exactly one main process')
    return result[0]


def metadata(adb, serial, package):
    dump = adb_call(adb, serial, 'shell', 'dumpsys', 'package', package)
    def field(key, pattern):
        match = re.search(r'(?m)^\s*' + key + '=' + pattern, dump)
        return match[1] if match else None
    model = adb_call(adb, serial, 'shell', 'getprop', 'ro.product.model')
    release = adb_call(adb, serial, 'shell', 'getprop', 'ro.build.version.release')
    return dict(model=model[:80] if re.fullmatch(r'[\w .()+-]{1,80}', model) else None,
                android=release if re.fullmatch(r'[0-9.]{1,20}', release) else None,
                version_name=field('versionName', r'([A-Za-z0-9._+-]{1,64})\s*$'),
                version_code=field('versionCode', r'(\d{1,12})(?:\s|$)'),
                physical_device='candidate; emulator heuristics passed')


class Capture:
    def __init__(self, adb, serial, pid):
        self.events = []
        self.lock = threading.Lock()
        self.step = 'setup'
        self.overflow = False
        # Restrict by app PID and tag; raw log lines stay in memory only.
        self.proc = subprocess.Popen([adb, '-s', serial, 'logcat', '-v', 'brief',
                                      '--pid='+pid, '-T', '1', 'flutter:I', '*:S'],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, errors='replace')
        self.thread = threading.Thread(target=self.read, daemon=True)
        self.thread.start()

    def read(self):
        for line in self.proc.stdout:
            event = parse_event(line)
            if event is not None:
                with self.lock:
                    if len(self.events) >= 5000:
                        self.overflow = True
                    else:
                        self.events.append(dict(event, captured_at=utc_now(), step=self.step))

    def set_step(self, step):
        with self.lock:
            self.step = step

    def close(self):
        was_running = self.proc.poll() is None
        if was_running:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.thread.join(timeout=5)
        return was_running and not self.thread.is_alive() and not self.overflow


def summarize(events):
    # Source-specific observations, not a claim of confirmed production root cause.
    labels = set()
    for e in events:
        kind = e['event']
        if kind == 'scope_changed':
            if e['identity']:
                labels.add('account_or_tenant_scope_changed')
            elif e['route'] or e['endpoint']:
                labels.add('route_or_endpoint_scope_changed')
        elif kind in ('revoked_401', 'revoked_403', 'revoked_scope',
                      'transport_offline', 'receipt_pending', 'reply_failed'):
            labels.add(kind)
    return sorted(labels)


def self_test():
    good = [
        ('XCAGI_CHAT_DIAG event=scope_changed source=external_reload route=true identity=false endpoint=false generation=3', 'scope_changed'),
        ('I/flutter: XCAGI_CHAT_DIAG event=revoked_403', 'revoked_403'),
        ('I/flutter: XCAGI_CHAT_DIAG event=first_token elapsed_ms=25', 'first_token'),
        ('XCAGI_CHAT_DIAG event=generation_advanced generation=9', 'generation_advanced'),
    ]
    for line, expected in good:
        assert parse_event(line)['event'] == expected
    for line in ('Authorization: Bearer private', 'XCAGI_CHAT_DIAG event=first_token elapsed_ms=25 token=private',
                 'XCAGI_CHAT_DIAG event=reply_failed elapsed_ms=oops', 'XCAGI_CHAT_DIAG event=arbitrary',
                 'XCAGI_CHAT_DIAG event=scope_changed source=secret route=true identity=false endpoint=false generation=3'):
        assert parse_event(line) is None
    events = [parse_event(good[0][0]), parse_event(good[1][0])]
    assert summarize(events) == ['revoked_403', 'route_or_endpoint_scope_changed']
    print('Self-test passed: 10 assertions; no device contacted.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--adb', default='adb')
    p.add_argument('--serial', default='')
    p.add_argument('--package', default=PACKAGE)
    p.add_argument('--build-sha', default='', help='Optional operator-supplied APK source SHA, not verified by script')
    p.add_argument('--out', default='android-ppt-chat-recheck.json')
    p.add_argument('--self-test', action='store_true')
    args = p.parse_args()
    if args.self_test:
        self_test()
        return 0
    if not shutil.which(args.adb):
        p.error('ADB not installed or not on PATH')
    if not re.fullmatch(r'[A-Za-z0-9_.]+', args.package):
        p.error('Invalid package')
    if args.build_sha and not re.fullmatch(r'[0-9a-fA-F]{7,40}', args.build_sha):
        p.error('Invalid source SHA')
    out = Path(args.out)
    if out.exists():
        p.error('Output exists; choose a new --out')
    serial = select_device(args.adb, args.serial)
    pid = active_pid(args.adb, serial, args.package)
    info = metadata(args.adb, serial, args.package)
    cap = Capture(args.adb, serial, pid)
    rows = []
    intact = True
    started = utc_now()
    print('Use a test account and non-sensitive content. No automated sends. p=pass / f=fail / b=blocked')
    try:
        for key, instruction in STEPS:
            cap.set_step(key)
            start = time.monotonic()
            print('\n' + instruction)
            while True:
                result = input('观察结果 [p/f/b]: ').strip().lower()
                if result in ('p', 'f', 'b'):
                    break
            try:
                pid_same = active_pid(args.adb, serial, args.package) == pid
            except RuntimeError:
                pid_same = False
            rows.append(dict(step=key, operator_observation={'p':'pass','f':'fail','b':'blocked'}[result],
                             elapsed_ms=int((time.monotonic()-start)*1000), same_pid=pid_same))
            if not pid_same or cap.proc.poll() is not None:
                intact = False
                print('App process or logcat changed; capture no longer continuous. Restart recheck.')
                break
    except (KeyboardInterrupt, EOFError):
        intact = False
    finally:
        intact = cap.close() and intact
    events = cap.events
    complete = len(rows) == len(STEPS) and intact
    # Manual observations never establish automated proof of delivery or no duplication.
    report = dict(schema='xcagi.android.ppt-chat-recheck.v1', started_at=started, ended_at=utc_now(),
                  package=args.package, device=info, source_sha_operator_supplied=args.build_sha or None,
                  capture_complete=complete, diagnostic_events_present=bool(events),
                  steps=rows, events=events, observed_indicators=summarize(events),
                  status='requires_independent_review' if complete and events else 'inconclusive',
                  evidence_boundary='Operator observations plus allowlisted client logs only; verify original server receipts/artifact separately. No automatic pass or root cause assertion.')
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
        f.write('\n')
    print('Report:', out, '| status:', report['status'])
    return 0 if complete and events else 2


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print('Recheck blocked:', type(exc).__name__)
        raise SystemExit(2)
