"""只读本机代理配置。运行参数留在服务端，页面只接收名称与能力。"""
import hashlib
import json
import os
import re
import sqlite3
import struct
import winreg
from collections import Counter
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

import psutil
import win32api
import win32con
import yaml

BASE = Path(__file__).resolve().parents[1]
V2 = BASE.parent / 'v2rayN-windows-64-desktop/v2rayN-windows-64'
TYPES = {1: 'VMess', 2: '自定义', 3: 'SS', 4: 'SOCKS5', 5: 'VLESS', 6: 'Trojan',
         7: 'Hysteria2', 8: 'TUIC', 9: 'WireGuard', 10: 'HTTP', 11: 'AnyTLS'}
ALLOWED = {'vless', 'vmess', 'trojan', 'ss', 'socks5', 'http', 'hysteria2', 'tuic', 'anytls'}


def ident(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:24]


def title(s):
    s = re.sub(r'\S*://\S+|\S{32,}|[\w.+-]+@[\w.-]+', '•••', str(s or ''))
    return ' '.join(s.split())[:90] or '未命名'


def convert(r):
    """仅将已适配的协议转换成 Mihomo outbound，不降低证书校验要求。"""
    kind, net, tls = r['ConfigType'], r['Network'] or 'raw', r['StreamSecurity'] or ''
    opt = json.loads(r['ProtoExtra'] or '{}')
    tr = json.loads(r['TransportExtra'] or '{}')
    if (str(r['AllowInsecure']).lower() in ('1', 'true') or r['PreSocksPort']
            or r.get('Finalmask') or r.get('Cert') or r.get('CertSha') or r.get('EchConfigList')
            or r.get('Mldsa65Verify') or r.get('VerifyPeerCertByName') or r.get('chained')):
        return
    p = dict(server=r['Address'], port=int(r['Port']))
    if not p['server'] or not 0 < p['port'] < 65536:
        return
    if kind in (4, 10) and not tls and net in ('raw', 'tcp'):
        p.update(type='socks5' if kind == 4 else 'http')
        if r['Username']:
            p.update(username=r['Username'], password=r['Password'] or '')
        return p
    if kind == 7 and not opt.get('Ports') and not opt.get('GeckoMinPacketSize'):
        p.update(type='hysteria2', password=r['Password'], sni=r['Sni'] or '')
        if opt.get('SalamanderPass'):
            p.update(obfs='salamander', **{'obfs-password': opt['SalamanderPass']})
        return p
    if kind not in (5, 6) or net not in ('raw', 'tcp', 'ws', 'grpc') or tls not in ('', 'tls', 'reality'):
        return
    if kind == 5:
        if opt.get('VlessEncryption') not in ('', 'none', None):
            return
        p.update(type='vless', uuid=r['Password'], tls=bool(tls), servername=r['Sni'] or '')
        if opt.get('Flow'):
            p['flow'] = opt['Flow']
    elif tls == 'tls':
        p.update(type='trojan', password=r['Password'], sni=r['Sni'] or '')
    else:
        return
    if tls == 'reality':
        p['reality-opts'] = {'public-key': r['PublicKey'], 'short-id': r['ShortId'] or ''}
    if r['Fingerprint']:
        p['client-fingerprint'] = r['Fingerprint']
    if r['Alpn']:
        p['alpn'] = [x.strip() for x in r['Alpn'].split(',') if x.strip()]
    if net == 'ws':
        p['network'] = 'ws'
        p['ws-opts'] = {'path': tr.get('Path') or '/', 'headers': {'Host': tr.get('Host') or r['Address']}}
    elif net == 'grpc':
        p['network'] = 'grpc'
        p['grpc-opts'] = {'grpc-service-name': tr.get('GrpcServiceName') or tr.get('Path') or ''}
    elif tr.get('RawHeaderType') not in ('none', '', None):
        return
    return p


def v2nodes(path):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        subs = {s['Id']: dict(s) for s in db.execute('SELECT * FROM SubItem')}
        for row in db.execute('SELECT * FROM ProfileItem WHERE ConfigType < 100'):
            item = dict(row)
            sub = subs.get(item['Subid'], {})
            item['chained'] = any(sub.get(k) for k in ('PrevProfile', 'NextProfile', 'PreSocksPort'))
            try:
                config = convert(item)
            except (ValueError, KeyError, TypeError, AttributeError):
                config = None
            yield (item['IndexId'], title(item['Remarks']), title(sub.get('Remarks') or '本地'),
                   TYPES.get(item['ConfigType'], '其他'), config, None)


# 进程列表只在一次扫描内共享。转发前仍通过 PID、创建时间和监听地址复核。
_processes = ContextVar('processes', default=None)


@contextmanager
def process_snapshot():
    token = _processes.set(list(psutil.process_iter(['name'])))
    try:
        yield
    finally:
        _processes.reset(token)


def processes():
    current = _processes.get()
    return current if current is not None else psutil.process_iter(['name'])


def program_roots():
    for key, suffix in [('LOCALAPPDATA', 'Programs'), ('ProgramFiles', ''), ('ProgramFiles(x86)', '')]:
        base = Path(os.environ.get(key, ''))
        if base.is_absolute() and not base.drive.startswith('\\'):
            yield base / suffix


def registered_apps():
    # 只使用已知客户端的安装信息，不解析卸载命令。
    apps = {'v2rayN': 'v2rayN.exe', 'Clash Verge': 'clash-verge.exe',
            'Clash Party': 'clash-party.exe', 'Mihomo Party': 'mihomo-party.exe'}
    for proc in processes():
        exe = (proc.info['name'] or '').lower()
        for label, names in PROGRAMS.items():
            if label in ('v2rayN', 'Clash Party', 'Clash Verge') and exe in names:
                try:
                    path = Path(proc.exe())
                    if path.is_absolute() and not path.drive.startswith('\\'):
                        yield label, path.parent
                except (OSError, psutil.Error):
                    continue
    for folder in program_roots():
        for name, exe in apps.items():
            for sub in dict.fromkeys((name, exe[:-4])):
                path = folder / sub
                if (path / exe).is_file() or (path / (name + '.exe')).is_file():
                    yield name, path
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for name, exe in apps.items():
            try:
                key = r'Software\Microsoft\Windows\CurrentVersion\App Paths' + '\\' + exe
                path = Path(winreg.QueryValue(hive, key).strip('"'))
                if (path.is_absolute() and not path.drive.startswith('\\')
                        and path.name.casefold() == exe.casefold() and path.is_file()):
                    yield name, path.parent
            except (OSError, ValueError, AttributeError):
                continue


def installations():
    """已存在的受信任程序位置。用户选择的 YAML 所在目录不用于查找可执行程序。"""
    configured = os.environ.get('MAGPIE_V2RAYN_DIR')
    folders = [Path(configured)] if configured and Path(configured).is_absolute() else [V2]
    folders.extend(path for app, path in registered_apps() if app == 'v2rayN')
    scoop = Path.home() / 'scoop/apps/v2rayn/current'
    if (scoop / 'v2rayN.exe').is_file():
        folders.append(scoop)
    return list(dict.fromkeys(folders))


def live_configs():
    # 只复用由本机正在运行的内核从同一份未变更配置中加载的独立入口。
    out = {}
    for p in processes():
        if not re.fullmatch(r'(mihomo|clash(-meta)?|clash-verge|verge-mihomo)(-[\w.-]+)?(\.exe)?',
                            p.info['name'] or '', re.I):
            continue
        try:
            args = p.cmdline()
            if '-f' in args:
                arg = args[args.index('-f') + 1]
                if arg == '-':
                    continue
                file = Path(arg)
            elif '-d' in args:
                file = Path(args[args.index('-d') + 1]) / 'config.yaml'
            else:
                continue
            if not file.is_absolute():
                file = Path(p.cwd()) / file
            if file.drive.startswith('\\') or file.suffix.lower() not in ('.yaml', '.yml'):
                continue
            file = file.resolve()
            if file.stat().st_mtime > p.create_time():
                continue
            out[file] = (p.pid, p.create_time(), listening(p))
        except (psutil.Error, OSError, IndexError, ValueError):
            continue
    return out


def listening(p):
    connections = p.net_connections if hasattr(p, 'net_connections') else p.connections
    return {c.laddr.port for c in connections('tcp') if c.status == 'LISTEN' and c.laddr.ip == '127.0.0.1'}


def clashnodes(path, live):
    if path.stat().st_size > 16_000_000:
        raise ValueError()
    doc = yaml.safe_load(path.read_text('utf-8-sig')) or {}
    items = [x for x in doc.get('proxies') or [] if isinstance(x, dict) and isinstance(x.get('name'), str)]
    counts = Counter(x['name'] for x in items)
    links = {}
    if live:
        for l in doc.get('listeners') or []:
            if (isinstance(l, dict) and l.get('listen') == '127.0.0.1'
                    and l.get('port') in live[2] and l.get('type') in ('mixed', 'http')
                    and not any(l.get(k) for k in ('users', 'rule', 'certificate', 'tls', 'auth'))
                    and not doc.get('authentication')):
                links[l.get('proxy')] = (live[0], live[1], l['port'])
    for i, node in enumerate(items):
        name = node['name']
        kind = str(node.get('type') or 'unknown').lower()
        unique = counts[name] == 1 and name.upper() not in ('DIRECT', 'REJECT', 'GLOBAL', 'PASS')
        usable = (unique and kind in ALLOWED and node.get('server') and node.get('port')
                  and not any(node.get(k) for k in ('dialer-proxy', 'skip-cert-verify', 'client-key',
                                                     'client-cert', 'interface-name', 'routing-mark')))
        yield (name if unique else [name, i], title(name), '本地配置', title(kind).upper(),
               node if usable else None, links.get(name) if unique else None)


PROGRAMS = {'v2rayN': ('v2rayn.exe',), 'Clash': ('clash.exe', 'clash for windows.exe', 'clash-win64.exe'),
            'FlClash': ('flclash.exe', 'flclashcore.exe'),
            'Clash Verge': ('clash-verge.exe',),
            'Clash Party': ('mihomo-party.exe', 'clash-party.exe', 'mihomo party.exe', 'clash party.exe'),
            'Mihomo': ('mihomo.exe',)}


@process_snapshot()
def app_icons():
    # 只按数据文件打开本机程序的首组图标资源，不运行程序，不加载 DLL 代码。
    files = {}
    for proc in processes():
        name = (proc.info['name'] or '').lower()
        if name == 'flclashcore.exe':
            continue  # FlClash 的图标在桌面程序里，先启动的内核没有图标资源。
        for label, names in PROGRAMS.items():
            if name in names and label not in files:
                try:
                    files[label] = Path(proc.exe())
                except (OSError, psutil.Error):
                    pass
    for directory in installations():
        if (directory / 'v2rayN.exe').is_file():
            files.setdefault('v2rayN', directory / 'v2rayN.exe')
            break
    icons = {}
    for label, path in files.items():
        try:
            handle = win32api.LoadLibraryEx(str(path), 0, win32con.LOAD_LIBRARY_AS_DATAFILE)
            try:
                first = win32api.EnumResourceNames(handle, win32con.RT_GROUP_ICON)[0]
                group = win32api.LoadResource(handle, win32con.RT_GROUP_ICON, first)
                entries = struct.iter_unpack('<BBBBHHIH', group[6:])
                # 首选 32 像素的高色深版本，保留原图像数据。
                entry = min(entries, key=lambda e: (abs((e[0] or 256)-32), -e[5]))
                raw = win32api.LoadResource(handle, win32con.RT_ICON, entry[-1])
                if len(raw) == entry[-2] and len(raw) <= 256 * 1024:
                    icons[label] = struct.pack('<HHHBBBBHHII', 0, 1, 1, *entry[:-1], 22) + raw
            finally:
                win32api.FreeLibrary(handle)
        except (win32api.error, OSError, IndexError, struct.error, ValueError):
            continue
    return icons


def sources(custom, live=None):
    home = Path.home()
    app = Path(os.environ.get('APPDATA', home))
    if live is None:
        live = live_configs()
    paths = {}

    def add(p, label):
        if p.is_file() and p.suffix.lower() in ('.db', '.yaml', '.yml'):
            paths.setdefault(p.resolve(), label)

    def scan(folder, label):
        add(folder / 'guiConfigs/guiNDB.db', 'v2rayN')
        add(folder / 'guiNDB.db', 'v2rayN')
        for d in [folder, folder / 'profiles']:
            for pat in ['*.yml', '*.yaml']:
                for p in d.glob(pat):
                    add(p, label)

    for folder in installations():
        add(folder / 'guiConfigs/guiNDB.db', 'v2rayN')
    if os.environ.get('LOCALAPPDATA'):
        scan(Path(os.environ['LOCALAPPDATA']) / 'v2rayN', 'v2rayN')
    for d, label in [(app / 'io.github.clash-verge-rev.clash-verge-rev', 'Clash Verge'),
                     (app / 'io.github.clash-verge-rev.clash-verge-rev/profiles', 'Clash Verge'),
                     (app / 'io.github.zzzgydi.clash-verge', 'Clash Verge'),
                     (app / 'clash-verge', 'Clash Verge'), (app / 'clash_win', 'Clash'),
                     (app / 'mihomo-party', 'Clash Party'), (app / 'clash-party', 'Clash Party'),
                     (app / 'clash-party/work', 'Clash Party'), (app / 'mihomo', 'Mihomo'),
                     (app / 'mihomo-party/work', 'Clash Party'), (app / 'v2rayN', 'v2rayN'),
                     (home / '.config/clash', 'Clash'), (home / '.config/mihomo', 'Mihomo')]:
        scan(d, label)
    # FlClash 会将当前订阅复制到运行配置。保留订阅文件作为稳定来源。
    flclash = app / 'com.follow/clash'
    profiles = [p for p in (flclash / 'profiles').glob('*') if p.suffix.lower() in ('.yaml', '.yml') and p.is_file()]
    for p in profiles or [flclash / 'config.yaml']:
        add(p, 'FlClash')
    for p in live:
        add(p, 'Mihomo')
    if custom:
        folder = Path(custom)
        if not folder.is_absolute() or str(folder).startswith('\\\\') or not folder.exists():
            raise ValueError('请填写本机已有的绝对路径')
        if folder.is_dir():
            scan(folder, '手动')
        elif folder.name.lower() == 'guindb.db' or folder.suffix.lower() in ('.yaml', '.yml'):
            add(folder, 'v2rayN' if folder.suffix.lower() == '.db' else '手动')
        else:
            raise ValueError('请选择 guiNDB.db 或 YAML 文件')
    running_names = {(p.info['name'] or '').lower() for p in processes()}
    result, errors = {}, 0
    for path, label in paths.items():
        source = ident(str(path).casefold())
        try:
            rows = list(v2nodes(path) if path.name.lower() == 'guindb.db' else clashnodes(path, live.get(path)))
            if not rows:
                continue
            modified = int(path.stat().st_mtime)
            running = path in live or bool(label != 'Mihomo' and running_names.intersection(PROGRAMS.get(label, ())))
            for key, name, group, kind, cfg, link in rows:
                # 订阅内标识不变时若服务器或凭据变化，也须用户重新确认。
                ref = ident(source, key, cfg)
                result[ref] = dict(id=ref, source=source, software=label, running=running, modified=modified,
                                   client=label + ' · ' + title(path.stem),
                                   group=group, name=name, kind=kind, config=cfg, link=link)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error, yaml.YAMLError, RecursionError):
            errors += 1
    return result, errors
