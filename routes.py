"""账号入口保持不变，切换仅影响新连接。没有可用出口时关闭连接。"""
import collections
import ctypes
import ipaddress
import json
import os
import re
import select
import socket
import socketserver
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

import psutil

from catalog import installations, listening, registered_apps, program_roots

ROOT = Path(__file__).resolve().parent
PACKAGE = json.loads((ROOT / 'package.json').read_bytes())
BUNDLED_CORES = ROOT / 'runtime/cores' if PACKAGE.get('portable') is True else None
if os.environ.get('MAGPIE_PROXY_CENTER') == '1' and ROOT.parent.name == 'node_modules':
    BUNDLED_CORES = Path(sys.executable).resolve().parent / 'cores'
    PACKAGE['coreVersions'] = PACKAGE['centerCoreVersions']


class Problem(Exception):
    pass


class InvalidNode(Problem):
    pass


@lru_cache(maxsize=1)
def core_dirs():
    folders = [d / 'bin' for d in installations()]
    for name, root in registered_apps():
        if name != 'v2rayN':
            folders.extend([root, root / 'resources', root / 'resources/sidecar', root / 'resources/files'])
    for root in program_roots():
        folders.extend([root / 'Xray', root / 'Mihomo'])
    return [folder for folder in dict.fromkeys(folders) if folder.is_dir()]


def core_path(var, bundled, names):
    # 免安装版只使用随包核验的程序，缺失时不切换到其他安装目录。
    if BUNDLED_CORES is not None:
        exe = BUNDLED_CORES / bundled
        return exe if exe.is_file() else None
    if os.environ.get(var):
        exe = Path(os.environ[var])
        return exe if exe.is_absolute() and exe.is_file() else None
    return next((d / n for d in core_dirs() for n in names if (d / n).is_file()), None)


def mihomo():
    return core_path('MAGPIE_MIHOMO', 'mihomo.exe', [
        'mihomo/mihomo-windows-amd64-v1.exe', 'mihomo/mihomo.exe',
        'mihomo/mihomo-windows-amd64.exe', 'mihomo/mihomo-windows-arm64.exe',
        'verge-mihomo.exe', 'mihomo.exe', 'mihomo-windows-amd64-v1.exe',
        'mihomo-windows-amd64.exe', 'mihomo-windows-arm64.exe'])


def child_job():
    # Windows 会在管理服务退出（含异常结束）时回收这个作业里的专用内核。
    dll = ctypes.WinDLL('kernel32', use_last_error=True)
    dll.CreateJobObjectW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(dll.CreateJobObjectW(None, None))
    limits = ctypes.create_string_buffer(144)
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000
    if not handle or not dll.SetInformationJobObject(handle, 9, limits, len(limits)):
        raise Problem('无法创建内核进程监控')
    return handle


def xray():
    return core_path('MAGPIE_XRAY', 'xray.exe', ['xray/xray.exe', 'xray.exe'])


MODES = ('auto', 'local', 'independent', 'xray', 'mihomo')


def supports_xray(cfg):
    # 只转换能完整保留认证、传输和证书选项的配置。
    common = {'type', 'server', 'port', 'name', 'udp'}
    if cfg.get('type') == 'socks5':
        return cfg.keys() <= common | {'username', 'password'} and not (cfg.get('password') and not cfg.get('username'))
    if cfg.get('type') != 'vless' or not cfg.get('tls'):
        return False
    common |= {'uuid', 'tls', 'servername', 'client-fingerprint'}
    if cfg.get('network') == 'ws':
        opts = cfg.get('ws-opts') or {}
        return (cfg.keys() <= common | {'network', 'ws-opts', 'alpn'} and
                isinstance(opts, dict) and opts.keys() <= {'path', 'headers'} and
                isinstance(opts.get('headers', {}), dict) and opts.get('headers', {}).keys() <= {'Host'})
    reality = cfg.get('reality-opts')
    return bool(isinstance(reality, dict) and reality.get('public-key') and
                cfg.keys() <= common | {'flow', 'reality-opts', 'alpn'} and
                reality.keys() <= {'public-key', 'short-id'} and cfg.get('flow') == 'xtls-rprx-vision')


def engines(node):
    cfg = node.get('config')
    if not cfg:
        return []
    choices = ['Xray'] if supports_xray(cfg) and xray() else []
    if mihomo():
        choices.append('Mihomo')
    return choices


def select_core(node, mode):
    if mode not in MODES:
        raise Problem('连接方式无效')
    if mode in ('auto', 'local') and node.get('link'):
        return 'local'
    if mode == 'local':
        raise Problem('未找到该节点专属的本机端口')
    for name in engines(node):
        if mode in ('auto', 'independent', name.lower()):
            return name
    raise Problem('所选内核不可用或不支持该节点，请检查高级选项')


# 证书必须包含相应 IPv4 SAN。无需通过系统 DNS 引导服务器域名。
DEFAULT_DOH = ('https://1.12.12.12/dns-query', 'https://223.5.5.5/dns-query')


def xray_body(node, port, interface, servers=DEFAULT_DOH):
    cfg = node['config']
    stream = dict(network='raw', sockopt=dict(interface=interface, domainStrategy='ForceIPv4'))
    if cfg['type'] == 'socks5':
        settings = dict(address=cfg['server'], port=cfg['port'])
        if cfg.get('username'):
            settings.update(user=cfg['username'], **{'pass': cfg.get('password', '')})
        protocol = 'socks'
    else:
        protocol = 'vless'
        settings = dict(address=cfg['server'], port=cfg['port'], id=cfg['uuid'],
                        flow=cfg.get('flow', ''), encryption='none')
        tls = dict(serverName=cfg.get('servername') or cfg['server'])
        if cfg.get('client-fingerprint'):
            tls['fingerprint'] = cfg['client-fingerprint']
        if cfg.get('alpn'):
            tls['alpn'] = cfg['alpn']
        if cfg.get('network') == 'ws':
            ws = cfg.get('ws-opts') or {}
            stream.update(network='ws', security='tls', tlsSettings=tls,
                          wsSettings=dict(path=ws.get('path') or '/', host=ws.get('headers', {}).get('Host') or tls['serverName']))
        else:
            reality = cfg['reality-opts']
            tls.setdefault('fingerprint', 'chrome')
            tls.update(publicKey=reality['public-key'], shortId=reality.get('short-id', ''))
            stream.update(security='reality', realitySettings=tls)
    body = dict(log=dict(loglevel='warning', dnsLog=False),
                dns=dict(servers=servers,
                         queryStrategy='UseIPv4', tag='dns'),
                inbounds=[dict(protocol='http', tag='input', port=port, listen='127.0.0.1')],
                outbounds=[dict(protocol='blackhole', tag='block'),
                           dict(protocol='freedom', tag='resolve', streamSettings=dict(sockopt=dict(interface=interface))),
                           dict(protocol=protocol, tag='selected', settings=settings, streamSettings=stream)],
                routing=dict(rules=[dict(type='field', inboundTag=[a], outboundTag=b)
                                    for a, b in [('input', 'selected'), ('dns', 'resolve')]]))
    return json.dumps(body).encode()


def payload(node, port, interface, servers=DEFAULT_DOH):
    outbound = dict(node['config'], name='selected')
    return json.dumps({'bind-address': '127.0.0.1', 'allow-lan': False, 'ipv6': False,
                       'log-level': 'warning', 'mode': 'rule', 'interface-name': interface,
                       'dns': {'enable': True, 'use-hosts': True, 'ipv6': False, 'listen': '',
                               'default-nameserver': servers, 'nameserver': servers,
                               'proxy-server-nameserver': servers, 'use-system-hosts': False},
                       'proxies': [outbound], 'rules': ['MATCH,REJECT'],
                       'listeners': [{'name': 'account', 'type': 'http', 'listen': '127.0.0.1',
                                      'port': port, 'proxy': 'selected'}]}).encode()


def loopback():
    name = next((name for name, addrs in psutil.net_if_addrs().items()
                 if any(a.address == '127.0.0.1' for a in addrs)), None)
    if not name:
        raise Problem('无回环接口')
    return name


class Backend:
    def __init__(self, node, interface, job, work, core, servers=DEFAULT_DOH):
        self.diagnostic = None
        self.process = None
        self.used = time.monotonic()
        self.temp = None
        self.connections = 0
        self.endpoint = node.get('endpoint')
        self.relay = None
        if core == 'local':
            pid, created, port = self.endpoint or node['link']
            try:
                client = psutil.Process(pid)
                if client.create_time() != created or port not in listening(client):
                    raise Problem('本地入口已变化，请重新扫描')
            except (psutil.Error, OSError):
                raise Problem('本地入口不可用，请重新扫描')
            self.owner, self.port = client, port
            return
        if self.endpoint:
            client = Backend(node, '', job, work, 'local')
            interface = loopback()
        self.use_xray = core == 'Xray'
        exe = xray() if self.use_xray else mihomo()
        if not exe or not node['config']:
            raise Problem('未找到独立内核或该协议尚未支持')
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.temp = tempfile.TemporaryDirectory(dir=work, prefix='engine-')
        args = [str(exe), '-d', self.temp.name, '-f', '-']
        opts = dict(cwd=self.temp.name, creationflags=subprocess.CREATE_NO_WINDOW,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            if self.endpoint:
                # 转换内核只连接插件的回环入口。由插件统一复核端口归属并连接客户端，
                # 使 HTTP 和 SOCKS5 遵循相同的客户端进程分流规则。
                self.relay = Entry(0, threading.Lock())
                self.relay.target = client
                node = dict(node, config=dict(node['config'], port=self.relay.server_address[1]))
            if self.use_xray:
                body = xray_body(node, self.port, interface, servers)
                args = [str(exe), 'run', '-c', 'stdin:']
                test = [str(exe), 'run', '-test', '-c', 'stdin:']
            else:
                body = payload(node, self.port, interface, servers)
                test = args + ['-t']
            if subprocess.run(test, input=body, timeout=10, **opts).returncode:
                raise InvalidNode('内核未接受节点参数')
            opts.update(stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            proc = self.process = subprocess.Popen(args, stdin=subprocess.PIPE, **opts)
            threading.Thread(target=self.drain, args=(proc.stdout,), daemon=True).start()
            with proc.stdin:
                if not ctypes.windll.kernel32.AssignProcessToJobObject(job, ctypes.c_void_p(int(proc._handle))):
                    raise Problem('无法托管内核')
                proc.stdin.write(body)
            self.owner = psutil.Process(proc.pid)
            for _ in range(50):
                if proc.poll() is not None:
                    break
                if self.port in listening(self.owner):
                    return
                time.sleep(.1)
            raise Problem('独立内核未就绪，请检查配置或端口')
        except BaseException:
            self.close()
            raise

    def drain(self, pipe):
        # 仅保留分类后的错误，不保存内核日志原文。
        with pipe:
            for line in pipe:
                reason = failure(line)
                if reason:
                    self.diagnostic = (time.monotonic(), reason)

    def alive(self):
        try:
            if not self.owner.is_running():
                return False
            if self.process is None:
                return self.port in listening(self.owner)
            if self.relay and not (self.relay.target and self.relay.target.alive()):
                return False
            return self.process.poll() is None
        except (OSError, psutil.Error):
            return False

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait(5)
        if self.relay:
            self.relay.close()
        if self.temp:
            self.temp.cleanup()


def failure(message, code=0):
    msg = message.lower()
    if code in (5, 6) or re.search(rb'dns resolve failed|no such host|failed to (?:lookup|resolve)|dns lookup failed', msg):
        return 'DNS 解析失败'
    if code == 67 or re.search(rb'proxy authentication required|connect tunnel failed, response 407|authentication failed|invalid user(?:name)? or password|socks.*auth.*fail', msg):
        return '代理认证失败'
    if code == 28 or re.search(rb'timed? ?out|deadline exceeded', msg):
        return '连接超时'
    if code == 60 or b'certificate verify failed' in msg:
        return '证书验证失败'
    if b'forcibly closed by the remote host' in msg or b'connection reset by peer' in msg:
        return '连接被重置'
    if code == 7 or b'connection refused' in msg:
        return '无法连接代理'


def latency(port, backend=None):
    # 只统计成功的 204 响应。单进程复用，不能把重建连接当作热请求。
    curl = Path(os.environ['SystemRoot']) / 'System32/curl.exe'
    command = [str(curl), '-q', '-fsS', '--fail-early', '--max-time', '6',
               '--noproxy', '', '-x', f'http://127.0.0.1:{port}',
               '-w', '%{response_code} %{num_connects} %{time_total} %{exitcode}\n']
    # 丢弃响应体，避免将异常响应页中的内容误读为计时结果。
    command += ['-o', os.devnull, 'https://cp.cloudflare.com/generate_204'] * 4
    start = time.monotonic()
    try:
        run = subprocess.run(command, timeout=26, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return dict(ok=False, reason='连接超时')
    samples, first = [], None
    for line in run.stdout.splitlines():
        match = re.fullmatch(rb'204 ([01]) (\d+\.\d+) 0', line)
        if not match:
            continue
        ms = round(float(match[2]) * 1000)
        if match[1] == b'1':
            if first is None:
                first = ms
        elif first is not None:
            samples.append(ms)
    if first is None:
        reason = failure(run.stderr, run.returncode)
        if backend and backend.diagnostic and backend.diagnostic[0] >= start:
            reason = backend.diagnostic[1]
        return dict(ok=False, reason=reason or '未收到 204 响应')
    return dict(ok=True, first=first, ms=round(statistics.median(samples)) if samples else None,
                samples=len(samples))


def probe(port, exit_info=True, backend=None):
    """只检查固定 HTTPS 地址，地区未知时单独报告连通性。"""
    curl = Path(os.environ['SystemRoot']) / 'System32/curl.exe'
    targets = ['https://www.gstatic.com/generate_204']
    if exit_info:
        targets.insert(0, 'https://www.cloudflare.com/cdn-cgi/trace')
    reason = None
    started = time.monotonic()
    for target in targets:
        start = time.monotonic()
        try:
            p = subprocess.run([str(curl), '-q', '-fsS', '--max-time', '10', '--noproxy', '',
                                '-x', 'http://127.0.0.1:' + str(port), target], capture_output=True,
                               timeout=13, creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            reason = reason or '连接超时'
            continue
        if not p.returncode:
            country = re.search(rb'^loc=([A-Z]{2})\s*$', p.stdout, re.M)
            address = re.search(rb'^ip=([0-9a-fA-F:.]+)\s*$', p.stdout, re.M)
            ip = ''
            if address and exit_info:
                try:
                    ip = str(ipaddress.ip_address(address[1].decode()))
                except ValueError:
                    pass
            return {'ok': True, 'ip': ip, 'ms': round((time.monotonic() - start) * 1000),
                    'country': country[1].decode() if country else ''}
        reason = reason or failure(p.stderr, p.returncode)
        if reason in ('代理认证失败', '无法连接代理'):
            break
    if backend and backend.diagnostic and backend.diagnostic[0] >= started:
        reason = backend.diagnostic[1]
    return {'ok': False, 'reason': reason or '代理连接或 TLS 握手失败'}


class Forward(socketserver.BaseRequestHandler):
    def handle(self):
        with self.server.lock:
            target = self.server.target
            if not target or not target.alive():
                return
            target.connections += 1
        try:
            with socket.create_connection(('127.0.0.1', target.port), timeout=5) as upstream:
                if not target.alive() or self.server.target is not target:
                    return
                self.request.settimeout(60)
                upstream.settimeout(60)
                streams = [self.request, upstream]
                while True:
                    ready = select.select(streams, [], [], 600)[0]
                    if not ready:
                        return
                    for src in ready:
                        buf = src.recv(65536)
                        if not buf:
                            return
                        (upstream if src is self.request else self.request).sendall(buf)
        except (OSError, psutil.Error):
            return
        finally:
            with self.server.lock:
                target.connections -= 1


class Entry(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 64
    target = None

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        return

    def __init__(self, port, lock):
        self.lock = lock
        super().__init__(('127.0.0.1', port), Forward)
        threading.Thread(target=self.serve_forever, args=(.1,), daemon=True).start()

    def close(self):
        self.target = None
        self.shutdown()
        self.server_close()


class Pool:
    def __init__(self, work, interface):
        self.work, self.interface = work, interface
        self.job = child_job()
        self.engines, self.entries, self.health, self.failures = {}, {}, {}, {}
        self.attempts = collections.defaultdict(list)
        self.events = collections.deque(maxlen=25)
        self.lock = threading.RLock()
        self.network = ''
        self.servers = DEFAULT_DOH

    def note(self, text):
        self.events.appendleft(time.strftime('%H:%M:%S  ') + text)

    def key(self, node, mode):
        if not node:
            raise Problem('节点已移除或参数已改变，请重新选择')
        core = select_core(node, mode)
        if core != 'local' and not self.servers:
            raise Problem('DNS 设置异常，请在 DNS 与安全中重新应用策略')
        if core == 'local':
            return node['id'], core, node['link']
        return node['id'], core, (node.get('endpoint') or self.network, self.servers)

    def get(self, node, mode):
        with self.lock:
            key = self.key(node, mode)
            if key[1] != 'local' and not node.get('endpoint') and not self.network:
                self.network = self.interface()
                key = self.key(node, mode)
            old = self.engines.get(key)
            if old and old.alive():
                return old
            if old:
                old.close()
                del self.engines[key]
            now = time.monotonic()
            tries = self.attempts[key] = [t for t in self.attempts[key] if now - t < 300]
            if len(tries) >= 3:
                raise Problem('内核反复退出，暂停重试 5 分钟')
            tries.append(now)
            engine = self.engines[key] = Backend(node, self.network, self.job, self.work, key[1], self.servers)
            return engine

    def inspect(self, node, mode, speed=False):
        # 批量测试用的临时内核不加入长期池，不占用保活重试次数。
        with self.lock:
            key = self.key(node, mode)
            if key[1] != 'local' and not node.get('endpoint') and not self.network:
                self.network = self.interface()
                key = self.key(node, mode)
            engine = self.engines.get(key)
            reuse = bool(engine and engine.alive())
            if reuse:
                engine.connections += 1
            network, servers = self.network, self.servers
        if not reuse:
            engine = Backend(node, network, self.job, self.work, key[1], servers)
        try:
            if node.get('endpoint') and not engine.alive():
                raise Problem('本地入口已变化，请重新扫描')
            check = latency if speed else probe
            if node.get('endpoint') and not engine.process:
                # 直接让 curl 连接客户端可能命中不同于正式绑定的进程规则。
                entry = Entry(0, threading.Lock())
                try:
                    entry.target = engine
                    return check(entry.server_address[1], backend=engine)
                finally:
                    entry.close()
            return check(engine.port, backend=engine)
        finally:
            if reuse:
                with self.lock:
                    engine.connections -= 1
            else:
                engine.close()

    def reserve(self, port):
        if port not in self.entries:
            try:
                self.entries[port] = Entry(port, self.lock)
            except OSError:
                raise Problem('专属端口被占用，请检查后重试')
        return self.entries[port]

    def prepare(self, route, nodes):
        self.reserve(route['port'])
        for ref in [route['primary'], route.get('backup')]:
            if ref:
                self.get(nodes.get(ref), route['mode'])

    def reconcile(self, routes, nodes, paused=False):
        with self.lock:
            keep, ports = set(), set()
            for r in routes:
                port, mode = r['port'], r['mode']
                ports.add(port)
                self.failures.pop(port, None)
                try:
                    entry = self.reserve(port)
                    if paused:
                        entry.target = None
                        self.failures[port] = '已暂停'
                        continue
                    targets = []
                    for ref in [r['primary'], r.get('backup')]:
                        if not ref:
                            continue
                        try:
                            e = self.get(nodes.get(ref), mode)
                            keep.add(e)
                            if not r.get('backup') or self.health.get(e, True):
                                targets.append(e)
                        except (Problem, OSError, psutil.Error, subprocess.SubprocessError) as exc:
                            self.failures[port] = str(exc) if isinstance(exc, Problem) else '内核不可用'
                    chosen = targets[0] if targets else None
                    if entry.target is not chosen:
                        self.note(f'{port}  ' + ('更新出口' if chosen else '出口不可用'))
                    entry.target = chosen
                except Problem as exc:
                    self.failures[port] = str(exc)
            for port in set(self.entries) - ports:
                self.entries.pop(port).close()
            for key, engine in list(self.engines.items()):
                if engine in keep:
                    engine.used = time.monotonic()
                elif paused or (not engine.connections and time.monotonic() - engine.used > 30):
                    self.health.pop(engine, None)
                    engine.close()
                    del self.engines[key]
                    self.attempts.pop(key, None)

    def stale_link(self):
        with self.lock:
            return any(entry.target and (entry.target.endpoint or not entry.target.process) and not entry.target.alive()
                       for entry in self.entries.values())

    def check_backups(self, routes, nodes):
        with self.lock:
            candidates = set()
            for r in routes:
                if not r.get('backup'):
                    continue
                for ref in [r['primary'], r['backup']]:
                    try:
                        engine = self.engines.get(self.key(nodes.get(ref), r['mode']))
                        if engine and engine.alive():
                            candidates.add(engine)
                    except Problem:
                        continue
            for e in list(self.health):
                if e not in candidates:
                    del self.health[e]
        for engine in candidates:
            try:
                good = probe(engine.port, False)['ok']
            except (OSError, subprocess.SubprocessError):
                good = False
            with self.lock:
                if engine in self.engines.values():
                    self.health[engine] = good

    def describe(self, r, nodes):
        port = r['port']
        entry = self.entries.get(port)
        target = entry and entry.target
        msg = self.failures.get(port, '')
        if not target or not target.alive():
            return msg or '出口不可用'
        label = ('独立 Xray' if target.use_xray else '独立 Mihomo') if target.process else '本地联动'
        if target.endpoint:
            label = '跟随客户端' + (' · ' + label if target.process else '')
        if r.get('backup'):
            try:
                if target is self.engines.get(self.key(nodes.get(r['backup']), r['mode'])):
                    label += ' · 备用'
            except Problem:
                pass
        return label + (' · ' + msg if msg else '')

    def close(self):
        with self.lock:
            for e in self.entries.values():
                e.close()
            for e in self.engines.values():
                e.close()
            ctypes.windll.kernel32.CloseHandle(self.job)
