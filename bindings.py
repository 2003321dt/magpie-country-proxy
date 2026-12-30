"""Magpie 原生设置是绑定的唯一依据。专属端口仅保存本地路由标识。"""
import collections
import copy
import http.client
import json
import os
import re
import secrets
from pathlib import Path

import psutil
import win32crypt

from catalog import ident, title
from routes import MODES, Problem

DEFAULT = {'routes': {}, 'path': '', 'last': {}}


def decode(raw):
    return json.loads(raw.decode('utf-8-sig'))


def atomic(path, body):
    temp = path.with_name('.' + path.name + '.' + secrets.token_hex(6) + '.tmp')
    try:
        with temp.open('xb') as out:
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf8')


def commit(work, changes):
    """先校验整批版本。失败仅撤回仍为本次写入值的文件，避免覆盖后来编辑。"""
    if not changes:
        return
    old = {f.name: before.decode('utf-8-sig') if before else None for f, before, _ in changes}
    backup = win32crypt.CryptProtectData(encode(old), 'Magpie Proxy', None, None, None, 1)
    atomic(work / 'previous.dpapi', backup)
    done = []
    try:
        for f, before, after in changes:
            if (f.read_bytes() if f.exists() else None) != before:
                raise Problem('保存期间配置已变化，请刷新后重试')
            atomic(f, after)
            done.append((f, before, after))
        if any(f.read_bytes() != after for f, _, after in done):
            raise Problem('回读发现其他编辑，请刷新确认')
    except Exception as err:
        failed = False
        for f, before, after in reversed(done):
            try:
                if f.read_bytes() != after:
                    failed = True
                elif before is None:
                    f.unlink()
                else:
                    atomic(f, before)
            except OSError:
                failed = True
        if failed:
            raise Problem('部分配置已被其他程序改写，暂停操作，请检查原生设置和加密备份') from err
        raise


def accounts(directory, owner):
    gateway = decode((directory / 'gateway.json').read_bytes())
    match = re.fullmatch(r'(?:127\.0\.0\.1|localhost|0\.0\.0\.0):(\d+)', gateway.get('addr', ''))
    if gateway.get('pid') != owner or not match or psutil.Process(owner).name().lower() not in ('magpie.exe', 'magpie.com'):
        raise Problem('无法确认本机网关，请检查 Magpie 监听地址')
    h = http.client.HTTPConnection('127.0.0.1', int(match[1]), timeout=4)
    try:
        h.request('GET', '/v1/magpie/accounts')
        res = h.getresponse()
        if res.status != 200:
            raise Problem('本机网关未开放账号读取')
        return decode(res.read(4_000_000))['data']
    finally:
        h.close()


def mask(row):
    if row.get('kind') == 'key':
        return 'API Key · ' + row['id'][-4:]
    value = row.get('user', '').split('@')[0]
    return title(value[:2]) + '•••' + (value[-2:] if len(value) > 5 else '') + ' · ' + row['id'][-4:]


def key_for(row):
    if row.get('kind') == 'account':
        return row.get('user', '').strip().lower()
    if row.get('kind') == 'key' and re.fullmatch('[a-f0-9]{10}', row.get('id', '')):
        return row['id']
    return ''


def record(row):
    return ident(row['provider'], row['kind'], row['id'], key_for(row))


def reference_count(obj, value):
    if isinstance(obj, dict):
        return sum(reference_count(v, value) for v in obj.values())
    if isinstance(obj, list):
        return sum(reference_count(v, value) for v in obj)
    return int(obj == value)


def read_route(path):
    return decode(path.read_bytes()) if path.exists() else copy.deepcopy(DEFAULT)


def url(port):
    return 'http://127.0.0.1:' + str(port)


class Snapshot:
    def __init__(self, directory, work, rows):
        self.work = work
        self.rows = rows
        self.paths = [directory / 'settings.json', work / 'routes.json', directory / 'providers.json']
        self.raw = [p.read_bytes() if p.exists() else None for p in self.paths]
        self.original = [decode(raw) if raw else copy.deepcopy(blank) for raw, blank in
                         zip(self.raw, [{}, DEFAULT, {'providers': []}])]
        # 全新安装可先检测本机环境，内置账号仍按 editable 只读。已有专属路由时须核实原生配置。
        if self.raw[2] == b'' or (self.raw[2] is None and self.original[1]['routes']):
            raise Problem('请先在 Magpie 配置供应商')
        self.settings, self.state, self.config = copy.deepcopy(self.original)
        self.proxies = self.settings.get('proxies') or []
        self.providers = {p['id']: p for p in self.config['providers']}
        self.saved = {p['id']: p for p in self.proxies}
        self.routes = self.state['routes']
        if len(self.saved) != len(self.proxies) or len(self.providers) != len(self.config['providers']):
            raise Problem('发现重复标识，已暂停修改')
        self.by_id = {}
        self.duplicates = collections.Counter((r['provider'], key_for(r)) for r in rows)
        for r in rows:
            self.by_id[record(r)] = (r['provider'], key_for(r))
        self.ver = ident(self.original, sorted(self.by_id), sorted(self.duplicates.items()))

    def validate(self, version):
        if self.ver != version:
            raise Problem('配置或账号已变化。请刷新并重新确认，未覆盖原生设置')

    def display(self, ref):
        if not ref:
            return '跟随全局'
        if ref == 'direct':
            return '直连'
        if ref.startswith('@'):
            return title(self.saved[ref[1:]]['name']) if ref[1:] in self.saved else '已保存代理不存在'
        return '自定义地址'

    def binding(self, pid, k):
        p = self.providers.get(pid, {})
        return p.get('accountProxies', {}).get(k, '') if k else p.get('proxy', '')

    def listed(self):
        groups = {}
        for row in self.rows:
            pid, k = row['provider'], key_for(row)
            if pid not in groups:
                group = ident('provider', pid)
                self.by_id[group] = (pid, None)
                groups[pid] = self.item(group, title(row.get('providerName') or pid), True, True)
                groups[pid].update(provider=pid, rows=[])
            item = self.item(record(row), mask(row), row.get('on', False), False)
            groups[pid]['rows'].append(item)
        return sorted(groups.values(), key=lambda g: g['name'].casefold())

    def editable(self, pid, k):
        return pid in self.providers and (k is None or bool(k) and self.duplicates[pid, k] == 1)

    def item(self, rid, name, enabled, group):
        pid, k = self.by_id[rid]
        ref = self.binding(pid, k) if k or group else ''
        label = self.display(ref) if ref or group else '跟随供应商 · ' + self.display(self.binding(pid, None))
        return dict(id=rid, name=name, on=enabled, editable=self.editable(pid, k),
                    label=label, proxy=ref[1:] if ref.startswith('@') else ('custom' if ref and ref != 'direct' else ref),
                    changed=self.state['last'].get(rid, ident(ref)) != ident(ref))

    def count(self, key):
        hits = reference_count(self.config, '@' + key) + reference_count(self.settings, '@' + key)
        # 原生代理组中的成员以裸 ID 保存，也要保护手工填写同一入口地址的其他绑定。
        hits += sum(key in (p.get('members') or []) for p in self.proxies)
        if key in self.routes:
            addr = url(self.routes[key]['port'])
            hits += reference_count(self.config, addr) + reference_count(self.settings, addr)
            hits -= int(self.saved.get(key, {}).get('url') == addr)
        return hits

    def save(self):
        changes = []
        for path, raw, old, new in zip(self.paths, self.raw, self.original, [self.settings, self.state, self.config]):
            if old != new:
                changes.append((path, raw, encode(new)))
        if any((p.read_bytes() if p.exists() else None) != raw for p, raw in zip(self.paths, self.raw)):
            raise Problem('配置刚刚变化，请刷新后重试')
        commit(self.work, changes)

    def allocate(self, rid, pool):
        taken = {r['port'] for r in self.routes.values()}
        content = json.dumps([self.config, self.settings])
        for port in range(12001, 13001):
            if port in taken or ':' + str(port) in content:
                continue
            try:
                pool.reserve(port)
            except Problem:
                continue
            key = 'px' + secrets.token_hex(10)
            display = '专属 · ' + title(self.by_id[rid][0]) + ' · ' + str(port)
            new = dict(id=key, name=display, url=url(port))
            self.saved[key] = new
            self.proxies.append(new)
            self.settings['proxies'] = self.proxies
            self.settings['proxyNames'] = {**(self.settings.get('proxyNames') or {}), key: display}
            self.routes[key] = {'owner': rid, 'port': port}
            return key
        raise Problem('12001–13000 无可用端口')

    def assign(self, body, pool, nodes):
        targets = body.get('targets')
        if not isinstance(targets, list) or not 1 <= len(targets) <= 100 or len(set(targets)) != len(targets):
            raise Problem('请选择 1 至 100 个目标')
        choice = body['choice']
        if choice not in ('node', 'inherit', 'saved', 'direct'):
            raise Problem('请选择代理方式')
        if choice == 'saved' and body['saved'] not in self.saved:
            raise Problem('该代理已被删除')
        for rid in targets:
            if rid not in self.by_id or not self.editable(*self.by_id[rid]):
                raise Problem('账号无法准确匹配，未保存')
            pid, k = self.by_id[rid]
            p = self.providers[pid]
            previous = self.binding(pid, k)
            if choice == 'node':
                mode, main, backup = body['mode'], body['primary'], body.get('backup', '')
                if mode not in MODES or not main or main == backup:
                    raise Problem('请检查运行模式，主备节点不能相同')
                own = next((key for key, r in self.routes.items()
                            if r['owner'] == rid and self.saved.get(key, {}).get('url') == url(r['port'])
                            and self.count(key) == int(previous == '@' + key)), None)
                key = own or self.allocate(rid, pool)
                route = self.routes[key]
                route.update(mode=mode, primary=main, backup=backup)
                pool.prepare(route, nodes)
                ref = '@' + key
            elif choice == 'saved':
                ref = '@' + body['saved']
            else:
                ref = '' if choice == 'inherit' else 'direct'
            if ref != previous:
                if k is None:
                    if ref:
                        p['proxy'] = ref
                    else:
                        p.pop('proxy', None)
                elif ref:
                    p.setdefault('accountProxies', {})[k] = ref
                else:
                    p.get('accountProxies', {}).pop(k, None)
                    if not p.get('accountProxies'):
                        p.pop('accountProxies', None)
            self.state['last'][rid] = ident(ref)

    def remove(self, key):
        if key not in self.routes or self.count(key):
            raise Problem('仅可移除未引用的专属入口，请先解除绑定')
        if key in self.saved:
            if self.saved[key].get('url') != url(self.routes[key]['port']):
                raise Problem('此入口已由原生设置修改，请在原生设置管理')
            self.proxies.remove(self.saved[key])
            self.settings.get('proxyNames', {}).pop(key, None)
        del self.routes[key]
