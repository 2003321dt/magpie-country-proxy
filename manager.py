"""Magpie 插件的本地页面服务。仅管理同一网关的代理设置。"""
import base64
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = json.loads((ROOT / 'package.json').read_bytes())['version']
REGIONAL_STATE = Path(os.environ.get('MAGPIE_PROXY_REGIONAL_DIR', ROOT.parent)) / 'running.json'
sys.path.insert(0, str(ROOT))
try:
    import psutil
    import bindings
    import catalog
    import discovery
    import routes
    import dns_policy
    from routes import Problem
except ImportError:
    if __name__ == '__main__':
        sys.exit(78)  # 让插件宿主在管理页无法启动时提示检查 Python 依赖。
    raise


BRANDS = {
    'agy-cli': 'antigravity-color', 'antigravity': 'antigravity-color',
    'codex': 'openai', 'openai': 'openai', 'chatgpt': 'openai',
    'claude': 'claude-color', 'gemini': 'gemini-color', 'cursor': 'cursor',
    'copilot': 'githubcopilot', 'deepseek': 'deepseek-color', 'grok': 'grok',
    'kiro': 'kiro-color', 'minimax-code': 'minimax-color', 'integrate-api-nvidia': 'nvidia-color',
    'opencode-zen-free': 'opencode', 'qoder': 'qoder', 'qoder-cn': 'qoder',
    'qwenwork': 'qwen-color', 'trae-cn': 'trae', 'trae-global': 'trae',
    'workbuddy': 'workbuddy-color', 'workbuddy-ai': 'workbuddy-color',
}


def icon_file(path, mono=False):
    try:
        with path.open('rb') as src:
            raw = src.read(256 * 1024 + 1)
    except OSError:
        return None
    if not raw or len(raw) > 256 * 1024:
        return None
    mime = {'.svg': 'svg+xml', '.jpg': 'jpeg', '.ico': 'x-icon'}.get(path.suffix, path.suffix[1:])
    return dict(src='data:image/' + mime + ';base64,' + base64.b64encode(raw).decode(), mono=mono)


def physical():
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = """
    [Console]::OutputEncoding=[Text.UTF8Encoding]::new()
    $interfaces = @(Get-NetAdapter -Physical | Where-Object Status -eq Up | ForEach-Object ifIndex)
    Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' |
        Where-Object { $_.InterfaceIndex -in $interfaces } |
        Sort-Object { $_.RouteMetric + $_.InterfaceMetric } |
        Select-Object -First 1 -ExpandProperty InterfaceAlias
    """
    result = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    name = result.stdout.decode('utf-8-sig').strip()
    if result.returncode or name not in psutil.net_if_addrs():
        raise Problem('请检查物理网卡和 IPv4 默认路由')
    return name


def network_snapshot():
    stats = psutil.net_if_stats()
    return sorted((name, addr.address) for name, addresses in psutil.net_if_addrs().items()
                  if name in stats and stats[name].isup for addr in addresses if addr.family == socket.AF_INET)


class Manager:
    def __init__(self, directory, owner, interface=physical):
        self.directory = directory
        self.owner = owner
        self.work = directory / 'country-proxy'
        self.file = self.work / 'routes.json'
        self.work.mkdir(exist_ok=True)
        self.pool = routes.Pool(self.work, interface)
        self.lock = threading.RLock()
        self.enabled = threading.Event()
        self.nodes = {}
        self.environment = None
        self.errors = 0
        self.scanned = 0
        self.paused = False
        self.current = []
        self.checking = threading.BoundedSemaphore(3)
        self.dns_file = self.work / 'dns.json'
        self.negative = dns_policy.NegativeCache()
        try:
            self.dns = dns_policy.policy(bindings.decode(self.dns_file.read_bytes()), saved=True)
        except FileNotFoundError:
            self.dns = dns_policy.policy({'mode': 'auto'})
        except (ValueError, AttributeError, Problem, OSError):
            self.dns = dict(mode='invalid', servers=[])
            self.pool.note('DNS 设置异常，请在 DNS 与安全中重新应用策略')
        self.pool.servers = tuple(self.dns['servers'])
        self.compatible = []
        self.stop = threading.Event()

    @catalog.process_snapshot()
    def scan(self, path, strict=False):
        routes.core_dirs.cache_clear()
        live = catalog.live_configs()
        try:
            nodes, errors = catalog.sources(path, live)
        except (OSError, ValueError):
            if strict or not path:
                raise
            nodes, errors = catalog.sources('', live)
            errors += 1
            self.pool.note('附加目录不可用，请检查路径')
        manual = bindings.read_route(self.file).get('localPorts', [])
        environment, endpoints = discovery.inspect(live, manual)
        nodes = {**nodes, **endpoints}
        with self.lock:
            self.environment = environment
            self.compatible = dns_policy.compatible()
            self.nodes, self.errors, self.scanned = nodes, errors, time.monotonic()
            self.pool.note(f'已读取 {len(nodes) - len(endpoints)} 条配置节点、{len(endpoints)} 个本机入口')

    def snapshot(self):
        rows = bindings.accounts(self.directory, self.owner)
        return bindings.Snapshot(self.directory, self.work, rows)

    def regional(self):
        if not REGIONAL_STATE.exists():
            return None
        try:
            state = bindings.decode(REGIONAL_STATE.read_bytes())
            proc = psutil.Process(state['pid'])
            if proc.create_time() == state['created'] and proc.name().lower() == 'xray.exe':
                return len(catalog.listening(proc).intersection(range(11001, 11015)))
        except (ValueError, KeyError, OSError, psutil.Error):
            pass
        return 0

    def navigation(self, prefs=None):
        path = self.work / 'navigation.json'

        def valid(value):
            return (isinstance(value, dict) and value.keys() in ({'accounts', 'status'}, {'accounts', 'status', 'nodes'})
                    and all(isinstance(v, bool) for v in value.values()))

        if prefs is not None:
            if not valid(prefs):
                raise Problem('无效的导航设置')
            bindings.atomic(path, bindings.encode(prefs))
            return prefs
        try:
            saved = bindings.decode(path.read_bytes())
            if valid(saved):
                return saved
        except (OSError, ValueError):
            pass
        return {'accounts': False, 'status': True}

    def local_icons(self):
        # 仅返回本机数据，不请求供应商提供的远程地址。
        result = {}
        try:
            plugins = bindings.decode((self.directory / 'plugin-providers.json').read_bytes())
        except (ValueError, OSError):
            plugins = []
        for item in plugins if isinstance(plugins, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                continue
            src = item.get('icon')
            if isinstance(src, str) and src.startswith('data:image/') and len(src) <= 360000:
                result[item['id']] = dict(src=src)

        try:
            providers = bindings.decode((self.directory / 'providers.json').read_bytes())['providers']
        except FileNotFoundError:
            return result
        brands = BRANDS.copy()
        for p in providers:
            pid, name = p['id'], p.get('icon')
            if not isinstance(name, str):
                continue
            if re.fullmatch(r'file:[\da-f]{16}\.(svg|png|webp|jpg|jpeg|ico)', name):
                pic = icon_file(self.directory / 'icons' / name[5:])
                if pic:
                    result[pid] = pic
            elif name in BRANDS.values():
                brands[pid] = name

        for pid, name in brands.items():
            pic = icon_file(ROOT / 'ui/brands' / (name + '.svg'), mono=not name.endswith('-color'))
            if pic:
                if pid in result:
                    result[pid]['fallback'] = pic
                else:
                    result[pid] = pic
        return result

    def status(self):
        with self.lock:
            s = self.snapshot()
            groups = s.listed()
            public = []
            for n in self.nodes.values():
                item = {k: n[k] for k in ('id', 'name', 'group', 'kind', 'client', 'source')}
                item.update(software=n.get('software', '手动'), modified=n.get('modified', 0),
                            running=n.get('running', False))
                cfg = n.get('config') or {}
                item['endpoint'] = bool(n.get('endpoint'))
                item['risk'] = not item['endpoint'] and cfg.get('type') in ('http', 'socks5', 'vless') and not cfg.get('tls')
                item['local'] = bool(n['link'])
                item['engines'] = routes.engines(n)
                item['engine'] = next(iter(item['engines']), '')
                public.append(item)
            saved = []
            for k, p in s.saved.items():
                item = dict(id=k, name=catalog.title(p.get('name')), count=s.count(k))
                r = s.routes.get(k)
                if r:
                    entry = self.pool.entries.get(r['port'])
                    item['ready'] = bool(entry and entry.target and entry.target.alive())
                    own = p.get('url') == bindings.url(r['port'])
                    item.update(route=r, status=self.pool.describe(r, self.nodes) if own else '原生地址已改',
                                owned=own, test=own)
                elif p.get('url') in [bindings.url(i) for i in range(11001, 11015)]:
                    item.update(test=True, region=int(p['url'].rsplit(':', 1)[1]))
                saved.append(item)
            missing = [dict(id=k, port=r['port']) for k, r in s.routes.items() if k not in s.saved]
            return dict(pluginVersion=VERSION, environment=self.environment,
                        dns=self.dns, compatible=self.compatible, dnsDiagnostics=True,
                        folded=self.navigation(), regional=self.regional(), version=s.ver, groups=groups,
                        proxies=saved, nodes=public, errors=self.errors,
                        paused=self.paused, events=list(self.pool.events), missing=missing,
                        path=s.state.get('path', ''), globalName=s.display(s.settings.get('proxy') or '') if s.settings.get('proxy') else '系统默认')

    def load_routes(self):
        active = []
        cfg = bindings.read_route(self.file)
        if cfg['routes']:
            saved = bindings.decode((self.directory / 'settings.json').read_bytes()).get('proxies', [])
            addresses = {p['id']: p.get('url') for p in saved}
            for key, r in cfg['routes'].items():
                if not 12001 <= r['port'] <= 13000:
                    raise Problem('无效的专属入口')
                if addresses.get(key) == bindings.url(r['port']):
                    active.append(r)
        self.paused = bool(REGIONAL_STATE.exists() and bindings.decode(REGIONAL_STATE.read_bytes()).get('stopped_at'))
        self.current = active
        self.pool.reconcile(active, self.nodes, self.paused)

    def dns_action(self, action, body):
        if action in ('domain-test', 'dns-failure-test'):
            if not self.pool.servers:
                raise Problem('请先重新应用 DNS 策略')
            results = {}
            for name, exe in [('Xray', routes.xray()), ('Mihomo', routes.mihomo())]:
                if not exe:
                    results[name] = '未安装'
                    continue
                try:
                    if action == 'domain-test':
                        results[name] = dns_policy.remote_domain(name, self.work, self.pool.job, self.pool.servers)
                    else:
                        results[name] = dns_policy.failure_test(name, self.work, self.pool.job)
                except (Problem, OSError, psutil.Error, subprocess.SubprocessError):
                    results[name] = '未能验证'
            return results
        if action == 'dns-save' and body.get('previous') != self.dns:
            raise Problem('DNS 设置已更改，请刷新后重试')
        prefs = dns_policy.policy(body)
        checks = dns_policy.check(prefs['servers'], self.pool.interface())
        if action == 'dns-test':
            return dict(checks=checks)
        if any(c['result'] != '正常' for c in checks):
            raise Problem('有 DNS 服务未通过检测，原设置保持不变')
        with self.lock, self.pool.lock:
            if body.get('previous') != self.dns:
                raise Problem('DNS 设置已更改，请刷新后重试')
            old = self.pool.servers
            self.pool.servers = tuple(prefs['servers'])
            previous_keys = set(self.pool.engines)
            try:
                if not self.paused and old != self.pool.servers:
                    for route in self.current:
                        self.pool.prepare(route, self.nodes)
                bindings.atomic(self.dns_file, bindings.encode(prefs))
            except Exception:
                self.pool.servers = old
                for key in self.pool.engines.keys() - previous_keys:
                    self.pool.engines.pop(key).close()
                    self.pool.attempts.pop(key, None)
                raise
            self.dns = prefs
            self.pool.reconcile(self.current, self.nodes, self.paused)
            self.pool.note('独立内核 DNS 策略已更新')
        return self.status()

    def call(self, action, body):
        if not self.enabled.wait(15):
            raise Problem('正在初始化本地配置，请稍后刷新')
        if action == 'navigation':
            return self.navigation(body)
        if action == 'software-icons':
            return {name: 'data:image/x-icon;base64,' + base64.b64encode(raw).decode()
                    for name, raw in catalog.app_icons().items()}
        if action == 'icons':
            return self.local_icons()
        if action == 'state':
            return self.status()
        if action == 'rescan':
            with self.lock:
                self.scan(bindings.read_route(self.file).get('path', ''))
                self.load_routes()
            return self.status()
        if action in ('domain-test', 'dns-failure-test', 'dns-test', 'dns-save'):
            with self.checking:
                return self.dns_action(action, body)
        if action in ('probe', 'latency'):
            if self.paused:
                raise Problem('已手动停止代理，请先启动')
            if not self.checking.acquire(False):
                raise Problem('有检测正在进行')
            try:
                if body.get('node'):
                    node = self.nodes.get(body['node'])
                    mode = body.get('mode', 'auto')
                    if not node:
                        raise Problem('该节点已移除，请重新扫描')
                    core = routes.select_core(node, mode)
                    servers, interface = self.pool.servers, self.pool.network
                    if core != 'local' and self.negative.missing(node, servers, interface):
                        return dict(ok=False, reason='域名不存在 · NXDOMAIN')
                    try:
                        result = self.pool.inspect(node, mode, speed=action == 'latency')
                    except routes.InvalidNode as exc:
                        result = dict(ok=False, reason=str(exc))
                    if (core != 'local' and result.get('reason') == 'DNS 解析失败'
                            and self.negative.missing(node, servers, self.pool.network, verify=True)):
                        result['reason'] = '域名不存在 · NXDOMAIN'
                    if not result['ok']:
                        self.pool.note(node.get('software', '节点') + ' · ' + result['reason'])
                    return result
                if action != 'probe' or not body.get('saved'):
                    raise Problem('请选择待检测的节点')
                s = self.snapshot()
                key = body['saved']
                addr = s.saved.get(key, {}).get('url')
                for port in list(range(11001, 11015)) + list(self.pool.entries):
                    if addr == bindings.url(port):
                        entry = self.pool.entries.get(port)
                        return routes.probe(port, backend=entry.target if entry else None)
                raise Problem('仅检测本机地区或专属入口')
            finally:
                self.checking.release()
        if action not in ('apply', 'remove', 'path', 'local-port'):
            raise Problem('未知操作')
        with self.lock:
            s = self.snapshot()
            s.listed()
            s.validate(body.get('version'))
            try:
                if action == 'local-port':
                    if any(e['port'] == body.get('port') and not e['manual']
                           for e in (self.environment or {}).get('ports', [])):
                        raise Problem('此入口已自动识别，请直接选择或重新扫描')
                    discovery.change_port(s.state, body)
                elif action == 'path':
                    custom = body['path'].strip().strip('"')
                    if len(custom) > 512:
                        raise Problem('路径过长')
                    try:
                        self.scan(custom, strict=True)
                    except (ValueError, OSError):
                        raise Problem('请填写本机已有的目录、guiNDB.db 或 YAML 路径')
                    s.state['path'] = custom
                elif action == 'remove':
                    s.remove(body['saved'])
                else:
                    if body['choice'] == 'node':
                        if self.paused:
                            raise Problem('代理已手动停止，请先启动')
                        self.scan(s.state.get('path', ''))
                    s.assign(body, self.pool, self.nodes)
                s.save()
                if action == 'local-port':
                    self.scan(s.state.get('path', ''))
                self.pool.note({'apply': '已回读并确认代理绑定', 'path': '节点来源已更新',
                                'local-port': '本机入口已更新', 'remove': '专属入口已移除'}[action])
            except Exception:
                if action == 'path':
                    self.scan(bindings.read_route(self.file).get('path', ''))
                raise
            finally:
                self.load_routes()
            return self.status()

    def monitor(self):
        last_net, last_health = None, 0
        health = None
        while not self.stop.is_set():
            try:
                with self.lock:
                    if not self.scanned or time.monotonic() - self.scanned > 180 or self.pool.stale_link():
                        self.scan(bindings.read_route(self.file).get('path', ''))
                    if self.current:
                        net = network_snapshot()
                        if last_net is not None and net != last_net:
                            self.pool.network = ''
                        last_net = net
                    self.load_routes()
                    self.enabled.set()
                    if (not self.paused and any(r.get('backup') for r in self.current)
                            and time.monotonic() - last_health >= 90 and not (health and health.is_alive())):
                        last_health = time.monotonic()
                        health = threading.Thread(target=self.pool.check_backups, args=(self.current, self.nodes), daemon=True)
                        health.start()
            except Exception as e:
                self.pool.note('暂时无法刷新 · ' + type(e).__name__)
            self.stop.wait(5)


class Page(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, content='application/json', cors=False):
        if isinstance(body, dict):
            body = bindings.encode(body)
        self.send_response(code)
        self.send_header('Content-Type', content + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src data:; frame-ancestors 'self' http://wails.localhost; "
                         "base-uri 'none'; form-action 'none'")
        if cors and self.headers.get('Origin') == 'null':
            self.send_header('Access-Control-Allow-Origin', 'null')
            self.send_header('Access-Control-Allow-Methods', 'POST, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Manager')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def allowed(self):
        return (self.headers.get('Host') == self.server.host and
                self.headers.get('Origin') in (None, 'null', 'http://' + self.server.host))

    def do_GET(self):
        path = self.path.split('?')[0]
        if not self.allowed() or path not in ('/', '/index.html', '/app.css', '/app.js'):
            return self.reply(404, {})
        if path in ('/', '/index.html'):
            html = (ROOT / 'ui/index.html').read_bytes().replace(b'__MANAGER__', self.server.nonce.encode())
            return self.reply(200, html, 'text/html')
        self.reply(200, (ROOT / 'ui' / path[1:]).read_bytes(),
                   'text/css' if path.endswith('.css') else 'text/javascript')

    do_HEAD = do_GET

    def do_OPTIONS(self):
        self.reply(204 if self.allowed() else 403, b'', cors=self.allowed())

    def do_POST(self):
        if not self.allowed():
            return self.reply(403, {})
        try:
            size = int(self.headers.get('Content-Length', 0))
        except ValueError:
            return self.reply(400, {})
        if not 0 < size <= 32768:
            return self.reply(400, {})
        # Windows 上若带着未读请求体关闭连接，旧页面可能收到 TCP 重置而丢失 403。
        self.connection.settimeout(5)
        try:
            body = self.rfile.read(size)
        except OSError:
            return
        if not secrets.compare_digest(self.headers.get('X-Manager', ''), self.server.nonce):
            return self.reply(403, {}, cors=True)
        if len(body) != size or self.headers.get_content_type() != 'application/json':
            return self.reply(400, {})
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                return self.reply(400, {})
            result = self.server.manager.call(self.path[1:], data)
        except Problem as e:
            return self.reply(409, {'error': str(e)}, cors=True)
        except Exception as e:
            self.server.manager.pool.note('操作失败 · ' + type(e).__name__)
            return self.reply(500, {'error': '操作未确认，请刷新并检查本地配置 · ' + type(e).__name__}, cors=True)
        self.reply(200, result, cors=True)


def serve(directory, pid, parent, port):
    owner, host = psutil.Process(pid), psutil.Process(parent)
    if bindings.decode((directory / 'gateway.json').read_bytes())['pid'] != pid:
        return
    if owner.name().lower() not in ('magpie.exe', 'magpie.com') or (parent != pid and host.ppid() != pid):
        return
    server = ThreadingHTTPServer(('127.0.0.1', port), Page, bind_and_activate=False)
    server.allow_reuse_address = False
    server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    server.server_bind()
    server.server_activate()
    server.host = f'127.0.0.1:{port}'
    server.nonce = secrets.token_hex(32)
    manager = server.manager = Manager(directory, pid)
    monitor = threading.Thread(target=manager.monitor, daemon=True)
    monitor.start()
    server.timeout = 1
    # Magpie 桌面引导页只能读取插件静态资源，不能直接探测管理端口。
    marker = ROOT / 'page' / f'manager-ready-{port}.svg'
    try:
        bindings.atomic(marker, (ROOT / 'page/icon.svg').read_bytes())
    except OSError:
        # 只读安装仍可手动进入本机服务。
        marker = None
    try:
        while owner.is_running() and host.is_running():
            server.handle_request()
    finally:
        if marker:
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass
        manager.stop.set()
        server.server_close()
        with manager.lock:
            manager.pool.close()


if __name__ == '__main__':
    serve(Path(sys.argv[1]).resolve(), *map(int, sys.argv[2:5]))
