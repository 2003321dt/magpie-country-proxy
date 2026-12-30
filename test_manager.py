"""Windows 下运行 python -B -m unittest -v test_manager，使用独立配置和模拟账号。"""
import http.client
import json
import secrets
import threading
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import win32crypt

import bindings
import catalog
import manager
import routes
from routes import Problem


class ProxyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / 'country-proxy'
        self.work.mkdir()
        self.settings = self.root / 'settings.json'
        self.providers = self.root / 'providers.json'
        self.settings.write_bytes(bindings.encode({'theme': 'light', 'proxies': [
            {'id': 'base', 'name': 'Base', 'url': 'http://127.0.0.1:11001'}]}))
        self.providers.write_bytes(bindings.encode({'providers': [
            {'id': 'lab', 'proxy': '@base', 'models': ['demo'], 'accountProxies': {'second': 'direct'}}]}))
        self.rows = [dict(provider='lab', id='abc', kind='account', user='ONE@Example.invalid', on=True),
                     dict(provider='lab', id='a123456789', kind='key', on=True)]
        self.pool = Mock()

    def read(self):
        s = bindings.Snapshot(self.root, self.work, self.rows)
        group = s.listed()[0]
        self.account, self.key = [r['id'] for r in group['rows'][:2]]
        self.provider = group['id']
        return s

    def assign(self, s, targets, choice='node', primary='jp'):
        s.assign(dict(targets=targets, choice=choice, primary=primary, mode='auto'), self.pool, {})
        s.save()

    def test_embedded_page_can_recognize_expired_session(self):
        with manager.ThreadingHTTPServer(('127.0.0.1', 0), manager.Page) as server:
            server.host = f'127.0.0.1:{server.server_port}'
            server.nonce = secrets.token_hex(32)
            server.timeout = 3
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            conn = http.client.HTTPConnection(server.host, timeout=3)
            try:
                conn.request('POST', '/state', b'{}', {'Origin': 'null', 'X-Manager': secrets.token_hex(32)})
                response = conn.getresponse()
                self.assertEqual(response.status, 403)
                self.assertEqual(json.loads(response.read()), {})
                self.assertEqual(response.getheader('Access-Control-Allow-Origin'), 'null')
            finally:
                conn.close()
                worker.join()

    def test_navigation_is_separate_from_proxy_config(self):
        before = self.settings.read_bytes(), self.providers.read_bytes()
        prefs = {'accounts': True, 'status': False}
        with patch('bindings.accounts', return_value=self.rows):
            service = manager.Manager(self.root, 1)
            service.enabled.set()
            service.call('navigation', prefs)
            with self.assertRaises(Problem):
                service.call('navigation', {'accounts': 'false', 'status': False})
            self.assertEqual(manager.Manager(self.root, 1).status()['folded'], prefs)
            self.assertEqual(before, (self.settings.read_bytes(), self.providers.read_bytes()))
            self.assertFalse((self.work / 'routes.json').exists())

    def test_icons_use_local_custom_image_then_brand(self):
        custom = '0123456789abcdef.ico'
        (self.root / 'icons').mkdir()
        (self.root / 'icons' / custom).write_bytes(b'icon')
        self.providers.write_bytes(bindings.encode({'providers': [
            {'id': 'codex', 'icon': 'file:' + custom},
            {'id': 'deepseek', 'icon': 'deepseek-color'},
            {'id': 'lab', 'icon': 'file:../settings.json'}]}))
        (self.root / 'plugin-providers.json').write_bytes(bindings.encode([
            {'id': 'codex', 'icon': 'data:image/png;base64,AA=='},
            {'id': 'lab', 'icon': 'https://example.invalid/logo.png'}]))
        with patch('bindings.accounts', return_value=self.rows):
            service = manager.Manager(self.root, 1)
            service.enabled.set()
            icons = service.call('icons', {})
        self.assertEqual(icons['codex']['src'], 'data:image/x-icon;base64,aWNvbg==')
        self.assertTrue(icons['codex']['fallback']['mono'])
        self.assertTrue(icons['deepseek']['src'].startswith('data:image/svg+xml;base64,'))
        self.assertNotIn('lab', icons)

    def test_fixed_port_and_inheritance(self):
        s = self.read()
        self.assign(s, [self.account])
        after = self.providers.read_bytes()
        p = json.loads(after)['providers'][0]
        ref = p['accountProxies']['one@example.invalid']
        self.assertEqual(p['accountProxies']['second'], 'direct')
        self.assertEqual(p['models'], ['demo'])
        self.assertNotIn('one@example.invalid', json.dumps(s.listed()).lower())
        s = self.read()
        self.assertEqual(s.saved[ref[1:]]['url'], 'http://127.0.0.1:12001')
        self.assign(s, [self.account], primary='us')
        self.assertEqual(after, self.providers.read_bytes())
        self.assertEqual(self.read().routes[ref[1:]]['primary'], 'us')
        self.assign(self.read(), [self.account], 'inherit')
        self.assertEqual(self.read().providers['lab']['accountProxies'], {'second': 'direct'})
        self.assertEqual(self.read().providers['lab']['proxy'], '@base')

    def test_key_and_provider_remain_separate(self):
        s = self.read()
        self.assign(s, [self.key], 'direct')
        self.assign(self.read(), [self.provider], 'inherit')
        p = self.read().providers['lab']
        self.assertNotIn('proxy', p)
        self.assertEqual(p['accountProxies']['a123456789'], 'direct')

    def test_ambiguous_account_read_only(self):
        self.rows.append(dict(self.rows[0], id='other'))
        s = self.read()
        self.assertFalse(s.listed()[0]['rows'][0]['editable'])
        with self.assertRaises(Problem):
            self.assign(s, [self.account])

    def test_reference_in_group_protects_entry(self):
        self.assign(self.read(), [self.account])
        s = self.read()
        ref = next(iter(s.routes))
        s.proxies.append(dict(id='group', name='Group', members=[ref, 'base']))
        s.save()
        self.assign(self.read(), [self.account], primary='us')
        s = self.read()
        self.assertEqual(s.routes[ref]['primary'], 'jp')
        self.assertEqual(len(s.routes), 2)
        with self.assertRaises(Problem):
            s.remove(ref)

    def test_stale_draft_cannot_overwrite_external_change(self):
        draft = self.read()
        current = self.read()
        self.assign(current, [self.account], 'direct')
        self.assertEqual(self.read().listed()[0]['rows'][0]['proxy'], 'direct')
        with self.assertRaises(Problem):
            self.assign(draft, [self.account])
        self.assertEqual(len(self.read().proxies), 1)

    def test_interrupted_save_rolls_back(self):
        s = self.read()
        before = self.settings.read_bytes(), self.providers.read_bytes()
        replace = bindings.atomic

        def interrupt(path, body):
            if path == self.providers:
                raise OSError('test failure')
            replace(path, body)

        with patch.object(bindings, 'atomic', side_effect=interrupt):
            with self.assertRaises(OSError):
                self.assign(s, [self.account])
        self.assertEqual(before, (self.settings.read_bytes(), self.providers.read_bytes()))
        self.assertFalse((self.work / 'routes.json').exists())
        encrypted = (self.work / 'previous.dpapi').read_bytes()
        self.assertNotIn(b'127.0.0.1:11001', encrypted)
        recovered = json.loads(win32crypt.CryptUnprotectData(encrypted, None, None, None, 1)[1])
        self.assertEqual(json.loads(recovered['settings.json']), json.loads(before[0]))


class LocalInstallTest(unittest.TestCase):
    def test_v2rayn_directory_without_running_client(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            home = Path(temp).resolve()
            db = home / 'guiConfigs/guiNDB.db'
            db.parent.mkdir()
            db.touch()
            with (
                patch.dict(os.environ, {'MAGPIE_V2RAYN_DIR': str(home), 'APPDATA': str(home)}),
                patch.object(Path, 'home', return_value=home),
                patch('catalog.psutil.process_iter', return_value=[]),
                patch('catalog.v2nodes', return_value=[]) as read,
            ):
                catalog.sources('')
                read.assert_called_once_with(db)

    def test_local_pause_resumes_when_cleared(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            root = Path(temp)
            state = root / 'local/running.json'
            state.parent.mkdir()
            with patch.object(manager, 'REGIONAL_STATE', state), patch('manager.routes.Pool') as pool:
                service = manager.Manager(root, 1)
                state.write_text('{"stopped_at": 1}', encoding='utf8')
                service.load_routes()
                pool.return_value.reconcile.assert_called_with([], {}, True)
                state.write_text('{}', encoding='utf8')
                service.load_routes()
                pool.return_value.reconcile.assert_called_with([], {}, False)


class RoutingTest(unittest.TestCase):
    def test_core_capabilities(self):
        socks = {'config': dict(type='socks5', server='example.invalid', port=1080), 'link': None}
        ws = {'config': dict(type='vless', network='ws', tls=True, uuid='test',
                             server='example.invalid', port=443, **{'ws-opts': {'path': '/ws', 'headers': {'Host': 'site.invalid'}}})}
        with patch.object(routes, 'xray', return_value=True), patch.object(routes, 'mihomo', return_value=True):
            self.assertEqual(routes.engines(socks), ['Xray', 'Mihomo'])
            self.assertEqual(routes.engines(ws), ['Xray', 'Mihomo'])
            self.assertEqual(routes.engines({'config': {'type': 'hysteria2'}}), ['Mihomo'])
            self.assertEqual(routes.engines({'config': dict(socks['config'], tls=True)}), ['Mihomo'])
            self.assertEqual(routes.engines({'config': None}), [])
            self.assertRaises(routes.Problem, routes.select_core, {'config': {'type': 'ss'}}, 'xray')
        cfg = json.loads(routes.xray_body(ws, 12345, 'LAN'))
        out = next(x for x in cfg['outbounds'] if x['tag'] == 'selected')
        self.assertEqual(out['streamSettings']['wsSettings']['host'], 'site.invalid')
        self.assertEqual(out['streamSettings']['tlsSettings']['serverName'], 'example.invalid')
        self.assertEqual(cfg['outbounds'][0]['protocol'], 'blackhole')

    def test_probes_report_connectivity_separately(self):
        def answer(code, data=b'', msg=b''):
            return Mock(returncode=code, stdout=data, stderr=msg)
        with patch('routes.subprocess.run') as run:
            run.return_value = answer(0, b'loc=JP\n')
            self.assertEqual(routes.probe(12345)['country'], 'JP')
            run.return_value = answer(0, b'no location')
            self.assertEqual(routes.probe(12345)['country'], '')
            run.side_effect = [answer(28), answer(0)]
            self.assertTrue(routes.probe(12345)['ok'])
            run.side_effect = None
            for rc, text, expected in [(28, b'', '连接超时'), (6, b'', 'DNS 解析失败'),
                                       (56, b'CONNECT tunnel failed, response 407', '代理认证失败')]:
                run.return_value = answer(rc, msg=text)
                res = routes.probe(12345)
                self.assertFalse(res['ok'])
                self.assertEqual(res['reason'], expected)

    def test_dns_bootstrap_preserves_dynamic_node_and_tls(self):
        cfg = dict(server='edge.invalid', type='hysteria2', port=443, sni='site.invalid')
        answer = [(2, 1, 6, '', ('198.18.0.1', 443)), (2, 1, 6, '', ('1.1.1.1', 443))]
        with patch('routes.socket.getaddrinfo', return_value=answer) as lookup:
            body = json.loads(routes.payload({'config': cfg}, 12345, 'LAN'))
            self.assertEqual({call.args[0] for call in lookup.call_args_list}, {'doh.pub', 'dns.alidns.com'})
            self.assertEqual(body['hosts']['doh.pub'], ['1.1.1.1'])
            self.assertEqual(body['proxies'][0]['server'], 'edge.invalid')
            self.assertEqual(body['proxies'][0]['sni'], 'site.invalid')
            self.assertEqual(body['rules'], ['MATCH,REJECT'])
        with patch('routes.socket.getaddrinfo', return_value=answer[:1]):
            with self.assertRaisesRegex(Problem, 'DNS'):
                routes.payload({'config': cfg}, 12345, 'LAN')

    def test_engine_diagnostics_do_not_include_log_text(self):
        self.assertEqual(routes.failure(b'dial error: dns resolve failed: deadline exceeded'), 'DNS 解析失败')
        self.assertEqual(routes.failure(b'SOCKS authentication failed'), '代理认证失败')
        self.assertEqual(routes.failure(b'dial tcp: i/o timeout'), '连接超时')
        self.assertIsNone(routes.failure(b'unknown TLS response'))

    def test_connection_reset_is_reported_without_endpoint(self):
        for message in (b'example.invalid: An existing connection was forcibly closed by the remote host.',
                        b'read tcp example.invalid: connection reset by peer'):
            with self.subTest(message=message), patch('routes.subprocess.run') as run:
                run.return_value = Mock(returncode=35, stdout=b'', stderr=message)
                self.assertEqual(routes.probe(12345), {'ok': False, 'reason': '连接被重置'})
