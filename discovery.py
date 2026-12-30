"""仅从 Windows 和客户端声明的地址识别本机入口，不向未知端口发请求。"""
import json
import os
import platform
import re
import sys
import winreg
from pathlib import Path

import psutil
import yaml

import catalog
import routes


def internet_settings():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        r'Software\Microsoft\Windows\CurrentVersion\Internet Settings') as key:
        def get(name):
            try:
                return winreg.QueryValueEx(key, name)[0]
            except FileNotFoundError:
                return None

        return get('ProxyEnable') == 1, get('ProxyServer'), bool(get('AutoConfigURL'))


def system_ports(server):
    found = set()
    for part in server.split(';') if isinstance(server, str) else []:
        match = re.fullmatch(r'(?:(http|https|socks|socks5)\s*=\s*)?(?:(http|socks5)://)?'
                             r'(?:127\.0\.0\.1|localhost):([0-9]{1,5})/?', part.strip().lower())
        if match and 0 < int(match[3]) <= 65535:
            # https= 是 HTTPS 目标使用的 HTTP CONNECT 代理。
            kind = 'SOCKS5' if (match[2] or match[1] or '').startswith('socks') else 'HTTP'
            found.add((int(match[3]), kind))
    return found


def system_proxy():
    try:
        enabled, server, pac = internet_settings()
    except OSError:
        return '无法读取', set()
    ports = system_ports(server) if enabled else set()
    state = ('本机静态代理' if ports else '非本机或不支持的代理') if enabled else '未启用静态代理'
    return state + (' · 已配置 PAC' if pac else ''), ports


def xray_inbounds():
    for p in catalog.processes():
        if (p.info['name'] or '').lower() != 'xray.exe':
            continue
        try:
            args = p.cmdline()
            flags = [i for i, arg in enumerate(args) if arg in ('-c', '-config', '--config')]
            if len(flags) != 1:
                continue
            file = Path(args[flags[0]+1])
            if file.suffix.lower() != '.json':
                continue
            parent = p.parent()
            is_v2 = parent and parent.name().lower() == 'v2rayn.exe'
            if not file.is_absolute():
                if is_v2 and file == Path('config.json'):
                    file = Path(parent.exe()).parent / 'binConfigs' / file
                else:
                    file = Path(p.cwd()) / file
            if file.drive.startswith('\\') or file.stat().st_size > 16_000_000 or file.stat().st_mtime > p.create_time():
                continue
            for item in json.loads(file.read_bytes()).get('inbounds', []):
                kind = {'mixed': '混合', 'socks': 'SOCKS5', 'http': 'HTTP'}.get(item.get('protocol'))
                cfg = item.get('settings') or {}
                if (kind and item.get('listen') in ('127.0.0.1', 'localhost') and not cfg.get('accounts')
                        and cfg.get('auth') in ('noauth', '', None) and not cfg.get('allowTransparent')
                        and (item.get('streamSettings') or {}).get('security') in ('none', '', None)):
                    yield item.get('port'), kind, 'v2rayN' if is_v2 else 'Xray', p.pid
        except (OSError, ValueError, TypeError, IndexError, AttributeError, RecursionError, psutil.Error):
            continue


def declared_ports(path):
    try:
        if path.stat().st_size > 16_000_000:
            return
        config = yaml.safe_load(path.read_text('utf-8-sig'))
        if not isinstance(config, dict) or config.get('authentication'):
            return
        for key, kind in [('mixed-port', '混合'), ('port', 'HTTP'), ('socks-port', 'SOCKS5')]:
            if valid_port(config.get(key)):
                yield config[key], kind
    except (OSError, ValueError, TypeError, yaml.YAMLError, RecursionError):
        return


def mihomo_inbounds(live):
    for path, (pid, _, ports) in live.items():
        for port, kind in declared_ports(path):
            if port in ports:
                yield port, kind, 'Mihomo', pid


def valid_port(port):
    return type(port) is int and 0 < port <= 65535 and not (11001 <= port <= 11014 or 12001 <= port <= 13000)


def listeners(ports):
    # 只核对已声明端口的本机进程，不接受全网卡监听或插件自己的转发入口。
    if not ports:
        return {}
    owners = {}
    for c in psutil.net_connections('tcp'):
        if (c.status == 'LISTEN' and c.laddr.ip == '127.0.0.1' and c.laddr.port in ports
                and c.pid and c.pid != os.getpid()):
            owners.setdefault(c.laddr.port, set()).add(c.pid)
    result = {}
    for port, pids in owners.items():
        if len(pids) != 1:
            continue
        try:
            proc = psutil.Process(next(iter(pids)))
            if proc.ppid() == os.getpid() or port not in catalog.listening(proc):
                continue
            result[port] = (proc.pid, proc.create_time(), proc.exe().casefold())
        except (psutil.Error, OSError):
            continue
    return result


def change_port(state, body):
    port, kind = body.get('port'), body.get('kind')
    if not valid_port(port):
        raise routes.Problem('请输入有效的本机端口，避开地区和专属入口端口段')
    saved = state.get('localPorts', [])
    current = next((item for item in saved if item['port'] == port), None)
    if current and any(current['id'] in (r['primary'], r.get('backup')) for r in state['routes'].values()):
        raise routes.Problem('此入口仍在使用，请先更换对应的首选或备用节点')
    if body.get('remove') is True:
        if not current:
            raise routes.Problem('该手动入口已移除')
        saved.remove(current)
        return
    if kind not in ('HTTP', 'SOCKS5'):
        raise routes.Problem('请选择 HTTP 或 SOCKS5')
    try:
        owner = listeners({port}).get(port)
    except (psutil.Error, OSError):
        raise routes.Problem('无法核对监听进程，请检查客户端权限')
    if not owner:
        raise routes.Problem('未确认 127.0.0.1 上的监听，请检查端口和客户端')
    if current:
        saved.remove(current)
    saved.append(dict(port=port, kind=kind, id=catalog.ident('loopback', owner[2], port, kind)))
    state['localPorts'] = saved


def client_status(live):
    found = {'Clash Party' if name == 'Mihomo Party' else name: False
             for name, _ in catalog.registered_apps()}
    for p in catalog.processes():
        exe = (p.info['name'] or '').lower()
        for name, executables in catalog.PROGRAMS.items():
            if exe in executables and name != 'Mihomo':
                found[name] = True
    if live:
        found['Mihomo'] = True
    return found


def inspect(live, manual):
    system, declared = system_proxy()
    # 混合端口只产生一个入口，优先通过 HTTP 转发。
    candidates = {}
    for port, kind, name, pid in (*xray_inbounds(), *mihomo_inbounds(live)):
        if valid_port(port):
            candidates[port] = (kind, name, pid)
    # FlClash 会在内核启动后写入配置。只认运行配置声明且由该内核占用的入口。
    flclash = {p.pid for p in catalog.processes() if (p.info['name'] or '').lower() == 'flclashcore.exe'}
    if flclash and os.environ.get('APPDATA'):
        for port, kind in declared_ports(Path(os.environ['APPDATA']) / 'com.follow/clash/config.yaml'):
            candidates.setdefault(port, (kind, 'FlClash', None))
    for port, kind in sorted(declared):
        if valid_port(port):
            candidates.setdefault(port, (kind, 'Windows', None))
    extra = {item['port']: item for item in (manual or []) if isinstance(item, dict) and valid_port(item.get('port'))
             and item.get('kind') in ('HTTP', 'SOCKS5')}
    for port, item in extra.items():
        # 已手动确认的入口始终按原程序校验，系统代理的开关不应改变它的身份。
        candidates[port] = (item['kind'], '手动', None)

    try:
        owners = listeners(candidates)
    except (psutil.Error, OSError):
        owners = {}
    found, entries = {}, []
    for port, (kind, name, expected) in sorted(candidates.items()):
        owner = owners.get(port)
        if name == 'FlClash' and (not owner or owner[0] not in flclash or Path(owner[2]).name != 'flclashcore.exe'):
            fallback = next((k for p, k in sorted(declared) if p == port), None)
            if not fallback:
                continue
            kind, name = fallback, 'Windows'
        record = dict(port=port, kind=kind, source=name, system=any(p == port for p, _ in declared),
                      manual=port in extra, state='未确认监听')
        entries.append(record)
        if not owner or (expected and expected != owner[0]):
            continue
        pid, created, exe = owner
        # 此前 Windows 已识别为 HTTP 的 FlClash 端口沿用原绑定。
        identity = 'HTTP' if name == 'FlClash' and kind == '混合' else kind
        ref = catalog.ident('loopback', exe, port, identity)
        if name == '手动' and extra[port].get('id') != ref:
            record['state'] = '程序已变更，请重新添加'
            continue
        record.update(id=ref, state='监听中')
        cfg = dict(type='socks5', server='127.0.0.1', port=port) if kind == 'SOCKS5' else None
        link = (pid, created, port)
        label = 'HTTP / SOCKS5' if kind == '混合' else kind
        found[ref] = dict(id=ref, name=f'{name} · 127.0.0.1:{port}', kind=label, software='本机入口',
                          source=catalog.ident('loopback'), client='本机入口', group='跟随客户端出口',
                          running=True, modified=0, config=cfg, link=None if cfg else link, endpoint=link)
    report = dict(system=system, ports=entries, apps=client_status(live), python=platform.python_version(),
                  coreVersions=routes.PACKAGE.get('coreVersions', {}),
                  bundled=Path(sys.executable).parent == Path(__file__).resolve().parent / 'runtime',
                  curl=(Path(os.environ['SystemRoot']) / 'System32/curl.exe').is_file(),
                  xray=bool(routes.xray()), mihomo=bool(routes.mihomo()))
    return report, found
