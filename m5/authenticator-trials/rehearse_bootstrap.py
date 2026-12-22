"""Exercise the installed bootstrap browser and stopped-ledger readback with virtual UV."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import tempfile
import time

SOURCE = Path(__file__).resolve().parent

def record(obj):
    return json.dumps(obj, separators=(',', ':')).encode() + b'\n'

def line(stream):
    assert select.select([stream], [], [], 12)[0], 'process output timed out'
    result = stream.readline()
    assert result, 'process produced no record'
    return result

def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=4)

def process(stack, *args, **kw):
    child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, **kw)
    stack.callback(stop, child)
    return child

class BrowserTransportError(RuntimeError):
    """A CDP pipe failure. Messages contain only the method and transport state."""


class Browser:
    def __init__(self, child):
        self.child = child
        self.sequence = 0
        self.buffer = bytearray()

    def wait_ready(self):
        # Chrome opens the CDP pipe during cold startup. Keep launch time
        # outside the deadline for creating a renderer or running a ceremony.
        self.call("Browser.getVersion", timeout=30)

    def call(self, method, params=None, session=None, *, timeout=10):
        self.sequence += 1
        call = dict(id=self.sequence, method=method, params=params or {})
        if session:
            call['sessionId'] = session
        try:
            self.child.stdin.write(json.dumps(call).encode() + b'\0')
            self.child.stdin.flush()
        except BrokenPipeError:
            raise BrowserTransportError(f"{method} pipe closed") from None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if b'\0' not in self.buffer:
                if not select.select([self.child.stdout], [], [], max(0, deadline-time.monotonic()))[0]:
                    break
                observed = os.read(self.child.stdout.fileno(), 65536)
                if not observed:
                    raise BrowserTransportError(f"{method} pipe closed")
                self.buffer.extend(observed)
                continue
            frame, _, remainder = self.buffer.partition(b'\0')
            self.buffer = remainder
            result = json.loads(frame)
            if result.get('id') == self.sequence:
                assert 'error' not in result, (method, result.get('error', {}).get('code'))
                return result['result']
        if self.child.poll() is not None:
            raise BrowserTransportError(f"{method} process exited")
        raise BrowserTransportError(f"{method} timed out")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", type=Path, help="locked writ-serviced build")
    parser.add_argument("chromium", type=Path, help="local Chromium executable")
    args = parser.parse_args()
    if not __debug__:
        parser.error("run Python with assertions enabled")
    uid, gid = os.getuid(), os.getgid()
    if not uid or not gid or set(os.getgroups()) - {gid}:
        parser.error("run with non-root uid and gid and the configured service's group restrictions")
    with tempfile.TemporaryDirectory(prefix='writ-bootstrap-installed-') as directory, ExitStack() as stack:
        root = Path(directory)
        installed = root / 'writ-serviced'
        helper = root / 'bootstrap_delivery.py'
        config = root / 'service.json'
        shutil.copy2(args.service.resolve(strict=True), installed)
        shutil.copy2(SOURCE / helper.name, helper)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]

        def service(mode):
            return [installed, mode, "--config", config]

        config.write_text(json.dumps({
            'contract': 'writ-service-config/1', 'service': {'uid': uid, 'gid': gid},
            'identities': {'agent_uids': [4000001], 'desktop_uids': [4000100], 'job_uid': 4000200},
            'ledger': str(root / 'ledger.db'), 'snapshots': str(root / 'snapshots.db'),
            'keys': {'dir': str(root / 'keys')},
            'sockets': {'host': str(root / 'host.sock'), 'admin': str(root / 'admin.sock')},
            'host_bindings': [{'uid': 4000001, 'tenant_id': 'acme', 'project_id': 'web',
                               'principal_id': 'agent:a', 'roles': ['agent'], 'adapter_id': 'test',
                               'ingress_key_id': 'ingress/k1'}],
            'approval': {'port': port, 'channel': 'trial-approval', 'subject_issuer': 'writ-local'},
        }))
        subprocess.run(service('--init'), check=True, capture_output=True, timeout=10)
        subject = 'bootstrap-fixture'
        request = record(dict(contract='writ-bootstrap-status/1', subject=subject))
        private_req = root / 'status-request'
        private_req.write_bytes(request)
        def audit(expected):
            status = subprocess.run(service('--bootstrap-status'), input=request,
                                    check=True, capture_output=True, timeout=10)
            verified = subprocess.run(['python3', '-B', SOURCE / 'verify_readback.py', private_req],
                                      input=status.stdout, check=True, capture_output=True, timeout=10)
            assert json.loads(verified.stdout)['sequence'] == expected
        audit(None)

        begin = record(dict(contract='writ-bootstrap-begin/1', subject=subject, linked_identities=[]))
        aborted = process(stack, *service('--bootstrap-admin'), stderr=subprocess.DEVNULL)
        aborted.stdin.write(begin)
        aborted.stdin.flush()
        assert json.loads(line(aborted.stdout))['contract'] == 'writ-bootstrap-browser/1'
        aborted.stdin.close()
        assert aborted.wait(timeout=10) == 2
        audit(None)

        maintenance = process(stack, *service('--bootstrap-admin'), stderr=subprocess.DEVNULL)
        maintenance.stdin.write(begin)
        maintenance.stdin.flush()
        bundle = line(maintenance.stdout)
        delivery = process(stack, 'python3', '-B', helper)
        delivery.stdin.write(bundle)
        delivery.stdin.close()
        url = line(delivery.stdout).decode().strip()
        # Chromium's local CDP pipe reads FD 3 and writes FD 4. No debug
        # TCP port is opened and no browser records are written to logs.
        browser = Browser(process(
            stack, '/bin/sh', '-c', 'exec 3<&0 4>&1; exec "$@" </dev/null >/dev/null', 'browser',
            args.chromium.resolve(strict=True), '--headless', '--disable-background-networking', '--disable-component-update',
            '--disable-sync', '--no-first-run', '--no-default-browser-check', '--no-proxy-server',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost',
            '--remote-debugging-pipe', f'--user-data-dir={root / "profile"}', 'about:blank',
            stderr=subprocess.DEVNULL,
        ))
        target = browser.call('Target.createTarget', {'url': 'about:blank'})['targetId']
        session = browser.call('Target.attachToTarget', {'targetId': target, 'flatten': True})['sessionId']
        browser.call('WebAuthn.enable', session=session)
        browser.call('WebAuthn.addVirtualAuthenticator', {'options': {
            'protocol': 'ctap2', 'transport': 'usb', 'hasResidentKey': True,
            'hasUserVerification': True, 'isUserVerified': True, 'automaticPresenceSimulation': True,
        }}, session)
        browser.call('Page.navigate', {'url': url}, session)

        def evaluate(expression):
            reply = browser.call('Runtime.evaluate', dict(expression=expression, userGesture=True, returnByValue=True), session)
            assert 'exceptionDetails' not in reply, 'browser script failed'
            return reply['result'].get('value')

        def wait_for(expression):
            for _ in range(100):
                value = evaluate(expression)
                if value:
                    return value
                time.sleep(.05)
            raise AssertionError('browser condition timed out')
        wait_for("document.querySelector('#register') && !document.querySelector('#register').disabled")
        evaluate("document.querySelector('#register').click()")
        response = wait_for("document.querySelector('#response').value")
        stop(delivery)
        maintenance.stdin.write(response.encode() + b'\n')
        maintenance.stdin.close()
        result = json.loads(line(maintenance.stdout))
        assert maintenance.wait(timeout=10) == 0
        assert result['contract'] == 'writ-bootstrap-result/1'
        audit(result['sequence'])
        print('Installed service, private bootstrap browser delivery, CDP virtual UV, aborted-ceremony recovery and committed audit readback: PASS')

if __name__ == '__main__':
    main()
