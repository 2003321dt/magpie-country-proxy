'''独立内核的 DoH 设置与主动诊断。只保存策略，不记录查询域名或响应。'''
import ctypes
import http.client
import ipaddress
import json
import re
import select
import socket
import ssl
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psutil

import catalog
import routes
from routes import DEFAULT_DOH, Problem

KNOWN = {'https://doh.pub/dns-query': DEFAULT_DOH[0],
         'https://dns.alidns.com/dns-query': DEFAULT_DOH[1],
         'https://cloudflare-dns.com/dns-query': 'https://1.1.1.1/dns-query',
         'https://dns.google/dns-query': 'https://8.8.8.8/dns-query'}


def endpoint(url):
    match = re.fullmatch(r'https://([\d.]+)/dns-query', url) if isinstance(url, str) else None
    if match:
        try:
            ip = ipaddress.IPv4Address(match[1])
            if ip.is_global and not ip.is_multicast and not ip.is_reserved:
                return url
        except ValueError:
            pass
    raise Problem('仅支持 https://公网IPv4/dns-query，须能通过 IP 证书校验')


def compatible():
    # 只提取无分域限制的默认解析器，不导入客户端的分流规则或凭据。
    for folder in catalog.installations():
        try:
            data = json.loads((folder / 'binConfigs/config.json').read_bytes())
            urls = []
            for server in data['dns']['servers']:
                if isinstance(server, dict):
                    if (server.get('domains') or server.get('skipFallback') or server.get('expectIPs')
                            or server.get('unexpectedIPs') or server.get('port') not in (None, 0, 443)):
                        continue
                    server = server.get('address')
                if isinstance(server, str):
                    try:
                        urls.append(endpoint(KNOWN.get(server, server)))
                    except Problem:
                        pass
            if urls:
                return list(dict.fromkeys(urls))[:2]
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return []


def policy(body, saved=False):
    if not isinstance(body, dict):
        raise Problem('无法读取 DNS 设置')
    mode = body.get('mode')
    servers = body.get('servers')
    if mode == 'auto':
        servers = list(DEFAULT_DOH)
    elif mode == 'client':
        if not saved and servers != compatible():
            raise Problem('v2rayN 的 DNS 地址已变化，请重新扫描节点后再试')
    elif mode not in ('encrypted', 'custom'):
        raise Problem('未知 DNS 策略')
    if not isinstance(servers, list) or not 1 <= len(servers) <= 2:
        raise Problem('需要一到两个兼容的 DoH 服务')
    urls = list(dict.fromkeys(endpoint(url) for url in servers))
    if mode == 'encrypted' and not set(urls).issubset(DEFAULT_DOH):
        raise Problem('请选择内置加密 DNS')
    return dict(mode=mode, servers=urls)


def query(url, host, interface):
    '''在指定物理网卡上做独立 A 查询，只返回分类结果，无代理、重定向或明文回退。'''
    ip = endpoint(url).split('/')[2]
    luid, idx = ctypes.c_uint64(), ctypes.c_uint32()
    dll = ctypes.windll.iphlpapi
    if (dll.ConvertInterfaceAliasToLuid(interface, ctypes.byref(luid)) or
            dll.ConvertInterfaceLuidToIndex(ctypes.byref(luid), ctypes.byref(idx)) or not idx.value):
        return '网卡不可用'
    try:
        labels = host.rstrip('.').encode('idna').split(b'.')
        question = b''.join(bytes([len(x)]) + x for x in labels) + b'\0\0\1\0\1'
        wire = struct.pack('!6H', 0, 0x100, 1, 0, 0, 0) + question
        with socket.socket() as raw:
            raw.settimeout(4)
            raw.setsockopt(socket.IPPROTO_IP, 31, struct.pack('!I', idx.value))  # IP_UNICAST_IF
            raw.connect((ip, 443))
            with ssl.create_default_context().wrap_socket(raw, server_hostname=ip) as sock:
                headers = (f'POST /dns-query HTTP/1.1\r\nHost: {ip}\r\nConnection: close\r\n'
                           'Content-Type: application/dns-message\r\nAccept: application/dns-message\r\n'
                           f'Content-Length: {len(wire)}\r\n\r\n')
                sock.sendall(headers.encode() + wire)
                with http.client.HTTPResponse(sock) as response:
                    response.begin()
                    if response.status != 200 or response.headers.get_content_type() != 'application/dns-message':
                        return 'DoH 响应异常'
                    answer = response.read(65536)
        ident, flags, qd, an, _, _ = struct.unpack('!6H', answer[:12])
        if (ident or qd != 1 or not flags & 0x8000 or flags & 0x0200 or
                answer[12:len(wire)].lower() != question.lower()):
            return '响应不匹配'
        if flags & 15 == 3:
            return 'NXDOMAIN'
        if flags & 15:
            return '解析失败'
        pos = len(wire)
        for _ in range(an):
            while 0 < answer[pos] < 64:
                pos += answer[pos] + 1
            pos += 2 if answer[pos] >= 192 else 1
            kind, cls, _, size = struct.unpack('!HHIH', answer[pos:pos+10])
            pos += 10
            if kind == cls == 1 and size == 4 and ipaddress.IPv4Address(answer[pos:pos+4]).is_global:
                return '正常'
            pos += size
        return '无公网 IPv4'
    except ssl.SSLError:
        return 'TLS 校验失败'
    except TimeoutError:
        return '连接超时'
    except (ValueError, IndexError, OSError, struct.error, http.client.HTTPException):
        return '请求异常'


def check(servers, interface):
    def test(url):
        start = time.monotonic()
        result = query(url, 'www.cloudflare.com', interface)
        return dict(server=url, result=result, ms=round(1000 * (time.monotonic() - start)))
    with ThreadPoolExecutor(max_workers=2) as workers:
        return list(workers.map(test, servers))


class NegativeCache:
    '''只在内核报 DNS 错误后核实。每份配置内的同域名共用一分钟否定结果。'''
    def __init__(self):
        self.cache = {}
        self.lock = threading.Lock()

    def missing(self, node, servers, interface, verify=False):
        host = (node.get('config') or {}).get('server')
        if not isinstance(host, str) or not re.fullmatch(r'[\w-]+(?:\.[\w-]+)+', host, re.ASCII):
            return False
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            pass
        key = (node['source'], host, servers, interface)
        with self.lock:
            now = time.monotonic()
            self.cache = {k: t for k, t in self.cache.items() if t > now}
            if key in self.cache:
                return True
        if verify and servers and interface and all(query(url, host, interface) == 'NXDOMAIN' for url in servers):
            with self.lock:
                self.cache[key] = time.monotonic() + 60
            return True
        return False


def loopback():
    name = next((name for name, addrs in psutil.net_if_addrs().items()
                 if any(a.address == '127.0.0.1' for a in addrs)), None)
    if not name:
        raise Problem('无回环接口')
    return name


def failure_test(core, work, job):
    """本机故意断开 DoH 的 TLS 握手，确认独立内核报告解析失败且未连接模拟上游。"""
    with socket.socket() as resolver, socket.socket() as upstream:
        for listener in (resolver, upstream):
            listener.bind(('127.0.0.1', 0))
            listener.listen()
        url = f'https://127.0.0.1:{resolver.getsockname()[1]}/dns-query'
        cfg = dict(type='socks5', server='node-check.invalid', port=upstream.getsockname()[1])
        engine = routes.Backend({'config': cfg}, loopback(), job, work, core, (url,))
        try:
            with socket.create_connection(('127.0.0.1', engine.port), timeout=3) as client:
                client.sendall(b'CONNECT proxy-check.invalid:443 HTTP/1.1\r\nHost: proxy-check.invalid:443\r\n\r\n')
                end, attempted = time.monotonic() + 6, False
                while time.monotonic() < end:
                    ready = select.select([resolver, upstream], [], [], .1)[0]
                    if upstream in ready:
                        return '模拟上游收到了连接，请检查内核'
                    if resolver in ready:
                        with resolver.accept()[0] as request:
                            request.settimeout(1)
                            with request.makefile('rb') as stream:
                                if stream.read(2) != b'\x16\x03':
                                    return '未识别 TLS 握手'
                            attempted = True
                    elif attempted and engine.diagnostic and engine.diagnostic[1] == 'DNS 解析失败':
                        return 'DoH 失败后已阻断'
                return '未能确认阻断'
        finally:
            engine.close()


def remote_domain(core, work, job, servers):
    """临时内核将测试域名送到本机模拟上游。上游只读目标类型，始终拒绝连接。"""
    target = b'proxy-check.invalid'
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        listener.settimeout(4)
        cfg = dict(type='socks5', server='127.0.0.1', port=listener.getsockname()[1])
        engine = routes.Backend({'config': cfg}, loopback(), job, work, core, servers)
        try:
            with socket.create_connection(('127.0.0.1', engine.port), timeout=3) as client:
                client.sendall(b'CONNECT ' + target + b':443 HTTP/1.1\r\nHost: ' + target + b':443\r\n\r\n')
                with listener.accept()[0] as upstream:
                    upstream.settimeout(3)
                    with upstream.makefile('rb') as stream:
                        greeting = stream.read(2)
                        if len(greeting) != 2 or greeting[0] != 5 or 0 not in stream.read(greeting[1]):
                            return '握手异常'
                        upstream.sendall(b'\x05\x00')
                        if stream.read(4) == b'\x05\x01\x00\x03' and stream.read(1+len(target)) == bytes([len(target)]) + target:
                            return '上游收到原域名'
                        return '未收到原域名'
        finally:
            engine.close()
