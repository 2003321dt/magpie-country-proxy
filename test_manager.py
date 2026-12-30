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
import dns_policy
import discovery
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

    def test_first_launch_without_provider_configuration(self):
        root = self.root / 'new'
        root.mkdir()
        service = manager.Manager(root, 1)
        self.addCleanup(service.pool.close)
        service.enabled.set()
        with (patch('bindings.accounts', return_value=[]), patch('catalog.psutil.process_iter', return_value=[]),
              patch('catalog.sources', return_value=({}, 0)), patch('discovery.system_proxy', return_value=('未启用', set())),
              patch('discovery.listeners', return_value={7890: (123, 1, 'app.exe')})):
            state = service.call('rescan', {})
            self.assertEqual(state['groups'], [])
            self.assertEqual(service.call('icons', {}), {})
            state = service.call('local-port', dict(port=7890, kind='HTTP', version=state['version']))
            self.assertTrue(state['environment']['ports'][0]['manual'])
            self.assertFalse((root / 'providers.json').exists())
            self.assertFalse((root / 'settings.json').exists())
        with patch('bindings.accounts', return_value=self.rows):
            state = service.call('state', {})
            group = state['groups'][0]
            self.assertFalse(group['editable'])
            self.assertFalse(group['rows'][0]['editable'])
            with self.assertRaisesRegex(Problem, '无法准确匹配'):
                service.call('apply', dict(choice='direct', targets=[group['rows'][0]['id']], version=state['version']))
            self.assertFalse((root / 'providers.json').exists())

    def test_local_port_can_be_selected_only_while_owned(self):
        service = manager.Manager(self.root, 1)
        self.addCleanup(service.pool.close)
        service.enabled.set()
        before = self.settings.read_bytes(), self.providers.read_bytes()
        with (patch('bindings.accounts', return_value=self.rows), patch('catalog.sources', return_value=({}, 0)),
              patch('catalog.psutil.process_iter', return_value=[]),
              patch('catalog.live_configs', return_value={}), patch('dns_policy.compatible', return_value=[]),
              patch('discovery.system_proxy', return_value=('未启用静态代理', set())),
              patch('discovery.xray_inbounds', return_value=[]),
              patch('discovery.listeners', return_value={7890: (123, 1, 'app.exe')}) as owners):
            state = service.call('rescan', {})
            self.assertEqual(state['environment']['ports'], [])
            state = service.call('local-port', dict(port=7890, kind='HTTP', version=state['version']))
            endpoint = state['environment']['ports'][0]
            self.assertTrue(endpoint['manual'])
            self.assertEqual(endpoint['id'], state['nodes'][0]['id'])
            self.assertTrue(state['nodes'][0]['local'])
            self.assertNotIn('app.exe', str(state))
            owners.return_value = {7890: (456, 2, 'replacement.exe')}
            state = service.call('rescan', {})
            self.assertEqual(state['nodes'], [])
            self.assertNotIn('id', state['environment']['ports'][0])
            state = service.call('local-port', dict(port=7890, remove=True, version=state['version']))
            self.assertEqual(state['environment']['ports'], [])
            self.assertEqual(before, (self.settings.read_bytes(), self.providers.read_bytes()))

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
            service.call('navigation', {**prefs, 'nodes': True})
            self.assertTrue(service.call('state', {})['folded']['nodes'])
            service.call('navigation', prefs)
            with self.assertRaises(Problem):
                service.call('navigation', {'accounts': 'false', 'status': False})
            self.assertEqual(manager.Manager(self.root, 1).status()['folded'], prefs)
            self.assertEqual(before, (self.settings.read_bytes(), self.providers.read_bytes()))
            self.assertFalse((self.work / 'routes.json').exists())

    def test_dns_save_checks_settings_and_preserves_bindings(self):
        before = self.settings.read_bytes(), self.providers.read_bytes()
        service = manager.Manager(self.root, 1, lambda: 'LAN')
        self.addCleanup(service.pool.close)
        service.enabled.set()
        with patch('bindings.accounts', return_value=self.rows), patch('dns_policy.check') as check:
            prefs = dict(mode='encrypted', servers=['https://223.5.5.5/dns-query'])
            body = dict(prefs, previous=service.call('state', {})['dns'])
            check.return_value = [dict(result='连接超时')]
            with self.assertRaises(Problem):
                service.call('dns-save', body)
            self.assertFalse((self.work / 'dns.json').exists())
            check.return_value = [dict(result='正常')]
            self.assertEqual(service.call('dns-save', body)['dns'], prefs)
            with self.assertRaisesRegex(Problem, '已更改'):
                service.call('dns-save', dict(body, mode='auto'))
            reloaded = manager.Manager(self.root, 1)
            self.addCleanup(reloaded.pool.close)
            reloaded.enabled.set()
            self.assertEqual(reloaded.call('state', {})['dns'], prefs)
            self.assertEqual(before, (self.settings.read_bytes(), self.providers.read_bytes()))

    def test_changed_client_resolver_requires_a_new_preview(self):
        service = manager.Manager(self.root, 1, lambda: 'LAN')
        self.addCleanup(service.pool.close)
        service.enabled.set()
        with patch('dns_policy.compatible', return_value=['https://8.8.8.8/dns-query']), patch('dns_policy.check') as check:
            with self.assertRaisesRegex(Problem, '重新扫描'):
                service.call('dns-test', dict(mode='client', servers=['https://1.1.1.1/dns-query']))
            check.assert_not_called()

    def test_corrupt_dns_settings_block_independent_routing(self):
        (self.work / 'dns.json').write_bytes(b'{')
        service = manager.Manager(self.root, 1, lambda: 'LAN')
        self.addCleanup(service.pool.close)
        service.enabled.set()
        service.nodes['demo'] = dict(id='demo', link=None, source='file',
                                     config=dict(type='socks5', server='edge.invalid', port=443))
        with patch('routes.xray', return_value=True), patch('routes.Backend') as engine:
            with self.assertRaisesRegex(Problem, 'DNS'):
                service.call('latency', {'node': 'demo'})
            engine.assert_not_called()

    def test_failed_policy_change_keeps_the_existing_route(self):
        service = manager.Manager(self.root, 1, lambda: 'LAN')
        self.addCleanup(service.pool.close)
        service.enabled.set()
        service.current = [dict(port=13000, primary='missing', mode='auto')]
        with patch('bindings.accounts', return_value=self.rows), patch('dns_policy.check', return_value=[dict(result='正常')]):
            old = service.call('state', {})['dns']
            body = dict(mode='encrypted', servers=['https://223.5.5.5/dns-query'], previous=old)
            with patch.object(service.pool, 'reserve'):
                with self.assertRaisesRegex(Problem, '节点已移除'):
                    service.call('dns-save', body)
            self.assertEqual(service.call('state', {})['dns'], old)
            self.assertFalse((self.work / 'dns.json').exists())

    def test_node_state_is_redacted_and_warns_about_plaintext(self):
        service = manager.Manager(self.root, 1)
        self.addCleanup(service.pool.close)
        service.enabled.set()
        service.nodes['local'] = dict(id='local', link=None, source='file', kind='SOCKS5', name='demo',
                                     client='Clash · demo', software='Clash', group='office', modified=1234,
                                     config=dict(type='socks5', server='edge.invalid', port=443))
        with patch('bindings.accounts', return_value=self.rows):
            row = service.call('state', {})['nodes'][0]
            self.assertTrue(row['risk'])
            self.assertEqual((row['software'], row['modified']), ('Clash', 1234))
            self.assertNotIn('edge.invalid', str(row))
            self.assertNotIn('config', row)
        with patch('routes.xray', return_value=True), patch.object(service.pool, 'inspect',
                                                                  side_effect=routes.InvalidNode('参数无效')):
            self.assertEqual(service.call('latency', {'node': 'local'}), dict(ok=False, reason='参数无效'))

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
    def test_system_proxy_is_local_enabled_and_redacted(self):
        server = 'http=localhost:7800;https=127.0.0.1:7800;socks=127.0.0.1:7801;ftp=example.invalid:88'
        self.assertEqual(discovery.system_ports(server), {(7800, 'HTTP'), (7801, 'SOCKS5')})
        self.assertEqual(discovery.system_ports('http://127.0.0.1:8181'), {(8181, 'HTTP')})
        for entry in ('user@example.invalid:80', '127.0.0.1:0', '127.0.0.1:65536', 'http://user@127.0.0.1:9111',
                      'localhost.example.invalid:8080', 'https://localhost:8080', '192.168.1.1:1080'):
            self.assertFalse(discovery.system_ports(entry))
        with patch('discovery.internet_settings', return_value=(False, server, True)):
            status, entries = discovery.system_proxy()
            self.assertFalse(entries)
            self.assertIn('PAC', status)
            self.assertNotIn('7800', status)

    def test_mihomo_and_windows_share_only_verified_entries(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            cfg = Path(tmp) / 'config.yaml'
            cfg.write_text('mixed-port: 7890\nsocks-port: 7891\nport: 7892\nexternal-controller: 127.0.0.1:9090\n')
            live = {cfg: (55, 42, {7890, 7891, 9090})}
            with (patch('catalog.psutil.process_iter', return_value=[]),
                  patch('discovery.internet_settings', return_value=(True, 'http=localhost:7890;socks=localhost:11001', False)),
                  patch('discovery.listeners', return_value={7890: (55, 42, 'app.exe'), 7891: (99, 56, 'other.exe')}),
                  patch('routes.mihomo', return_value=None), patch('routes.xray', return_value=None)):
                report, nodes = discovery.inspect(live, [])
                self.assertEqual([r['port'] for r in report['ports']], [7890, 7891])
                mixed, other = report['ports']
                self.assertTrue(mixed['system'])
                self.assertEqual(mixed['kind'], '混合')
                self.assertEqual(list(nodes), [mixed['id']])
                self.assertEqual(routes.select_core(nodes[mixed['id']], 'auto'), 'local')
                self.assertNotIn('id', other)
                cfg.write_text('socks-port: 7891\nauthentication: [required]\n')
                self.assertEqual(list(discovery.mihomo_inbounds(live)), [])

    def test_flclash_profile_and_verified_mixed_port(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            root = Path(tmp).resolve()
            folder = root / 'com.follow/clash'
            (folder / 'profiles').mkdir(parents=True)
            nodes = 'proxies: [{name: sample, type: http, server: example.invalid, port: 443}]\n'
            profile = folder / 'profiles/one.yaml'
            profile.write_text('port: 7891\n' + nodes)
            active = folder / 'config.yaml'
            active.write_text('mixed-port: 7890\nexternal-controller: 127.0.0.1:23453\n' + nodes)
            exe = str(root / 'flclashcore.exe').casefold()
            proc = Mock(pid=71, info={'name': 'FlClashCore.exe'})
            with (patch.dict(os.environ, {'APPDATA': str(root), 'LOCALAPPDATA': str(root)}),
                  patch('catalog.Path.home', return_value=root), patch('catalog.installations', return_value=[]),
                  patch('catalog.processes', return_value=[proc]), patch('catalog.registered_apps', return_value=[]),
                  patch('discovery.system_proxy', return_value=('本机静态代理', {(7890, 'HTTP')})),
                  patch('discovery.listeners', return_value={7890: (71, 123, exe), 23453: (71, 123, exe)}),
                  patch('routes.mihomo', return_value=None), patch('routes.xray', return_value=None)):
                rows, errors = catalog.sources('', {})
                self.assertEqual(errors, 0)
                self.assertEqual([(n['software'], n['running']) for n in rows.values()], [('FlClash', True)])
                self.assertEqual(next(iter(rows.values()))['source'], catalog.ident(str(profile).casefold()))
                report, entries = discovery.inspect({}, [])
                self.assertTrue(report['apps']['FlClash'])
                self.assertEqual([(p['port'], p['source'], p['kind'], p['system']) for p in report['ports']],
                                 [(7890, 'FlClash', '混合', True)])
                original = catalog.ident('loopback', exe, 7890, 'HTTP')
                self.assertEqual(routes.select_core(entries[original], 'auto'), 'local')
                profile.unlink()
                self.assertEqual(len(catalog.sources('', {})[0]), 1)
                with patch('discovery.system_proxy', return_value=('未启用静态代理', set())):
                    self.assertIn(original, discovery.inspect({}, [])[1])
                    with patch('discovery.listeners', return_value={7890: (72, 123, 'other.exe')}):
                        self.assertFalse(discovery.inspect({}, [])[1])
                    active.write_text('mixed-port: 7890\nauthentication: [required]\n')
                    self.assertFalse(discovery.inspect({}, [])[1])

    def test_one_process_listing_per_scan(self):
        with (tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp,
            patch('catalog.psutil.process_iter', return_value=[]) as processes,
            patch('catalog.sources', return_value=({}, 0)),
            patch('discovery.system_proxy', return_value=('未启用静态代理', set())),
        ):
            service = manager.Manager(Path(tmp), 1)
            self.addCleanup(service.pool.close)
            self.addCleanup(routes.core_dirs.cache_clear)
            service.scan('')
            self.assertEqual(processes.call_count, 1)
            service.scan('')
            self.assertEqual(processes.call_count, 2)

    def test_socks_entry_requires_original_listener_before_check(self):
        with (patch('catalog.psutil.process_iter', return_value=[]),
              patch('discovery.system_proxy', return_value=('本机静态代理', {(7800, 'SOCKS5')})),
              patch('discovery.xray_inbounds', return_value=[]),
              patch('discovery.listeners', return_value={7800: (42, 123, 'client.exe')}),
              patch('routes.mihomo', return_value=None), patch('routes.xray', return_value=True)):
            report, nodes = discovery.inspect({}, [])
            node = nodes[report['ports'][0]['id']]
            self.assertEqual(routes.select_core(node, 'auto'), 'Xray')
            with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
                pool = routes.Pool(Path(tmp), lambda: self.fail('本机入口无需物理网卡'))
                self.addCleanup(pool.close)
                with patch('routes.psutil.Process') as process:
                    process.return_value.create_time.return_value = 456
                    with self.assertRaisesRegex(Problem, '入口已变化'):
                        pool.inspect(node, 'auto')

    @patch('routes.BUNDLED_CORES', None)
    def test_clash_party_without_v2rayn(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            root = Path(tmp).resolve()
            app = root / 'Programs/Clash Party'
            exe = app / 'resources/files/mihomo.exe'
            exe.parent.mkdir(parents=True)
            exe.touch()
            (app / 'Clash Party.exe').touch()
            source = root / 'clash-party/work/config.yaml'
            source.parent.mkdir(parents=True)
            source.write_text('proxies: [{type: socks5, name: demo, server: example.invalid, port: 8080}]')
            with (patch.dict(os.environ, {'LOCALAPPDATA': str(root), 'APPDATA': str(root),
                                          'ProgramFiles': str(root), 'ProgramFiles(x86)': str(root),
                                          'MAGPIE_V2RAYN_DIR': str(root), 'MAGPIE_MIHOMO': '', 'MAGPIE_XRAY': ''}),
                  patch.object(Path, 'home', return_value=root), patch('catalog.psutil.process_iter', return_value=[]),
                  patch('catalog.winreg.QueryValue', side_effect=FileNotFoundError)):
                routes.core_dirs.cache_clear()
                self.addCleanup(routes.core_dirs.cache_clear)
                nodes, errors = catalog.sources('')
                self.assertEqual(errors, 0)
                self.assertEqual([n['software'] for n in nodes.values()], ['Clash Party'])
                self.assertEqual(routes.mihomo(), exe)
                self.assertEqual(routes.engines(next(iter(nodes.values()))), ['Mihomo'])

    @patch('routes.BUNDLED_CORES', None)
    def test_standard_install_without_running_client(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            root = Path(directory).resolve()
            app = root / 'Programs/v2rayN'
            db = app / 'guiConfigs/guiNDB.db'
            core = app / 'bin/xray/xray.exe'
            for f in (db, core, app / 'v2rayN.exe'):
                f.parent.mkdir(parents=True, exist_ok=True)
                f.touch()
            with (patch.dict(os.environ, {'LOCALAPPDATA': str(root), 'APPDATA': str(root),
                                         'MAGPIE_V2RAYN_DIR': '', 'MAGPIE_XRAY': ''}),
                  patch.object(Path, 'home', return_value=root),
                  patch('catalog.psutil.process_iter', return_value=[]),
                  patch('catalog.v2nodes', return_value=[]) as read):
                routes.core_dirs.cache_clear()
                self.addCleanup(routes.core_dirs.cache_clear)
                catalog.sources('')
                self.assertIn(db, [args[0][0] for args in read.call_args_list])
                self.assertEqual(routes.xray(), core)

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
                self.assertEqual([args[0][0] for args in read.call_args_list].count(db), 1)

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
    def test_portable_cores_are_selected_without_installed_clients(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            root = Path(tmp).resolve()
            external = root / 'external.exe'
            external.touch()
            with (patch.dict(os.environ, {'MAGPIE_XRAY': str(external), 'MAGPIE_MIHOMO': str(external)}),
                  patch('routes.BUNDLED_CORES', root)):
                socks = {'config': dict(type='socks5', server='example.invalid', port=1080)}
                anytls = {'config': dict(type='anytls', server='example.invalid', port=443)}
                self.assertEqual(routes.engines(socks), [])
                (root / 'mihomo.exe').touch()
                self.assertEqual(routes.select_core(socks, 'auto'), 'Mihomo')
                (root / 'xray.exe').touch()
                self.assertEqual(routes.xray(), root / 'xray.exe')
                self.assertEqual(routes.mihomo(), root / 'mihomo.exe')
                self.assertEqual(routes.select_core(socks, 'auto'), 'Xray')
                self.assertEqual(routes.select_core(anytls, 'auto'), 'Mihomo')
                with self.assertRaises(Problem):
                    routes.select_core(anytls, 'xray')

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

    def test_latency_separates_first_request_and_reuse(self):
        output = b'204 1 1.230 0\n204 0 0.090 0\n204 0 0.070 0\n204 0 0.150 0\n'
        with patch('routes.subprocess.run', return_value=Mock(returncode=0, stdout=output, stderr=b'')):
            result = routes.latency(12345)
            self.assertEqual(result['first'], 1230)
            self.assertEqual(result['ms'], 90)
            self.assertEqual(result['samples'], 3)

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

    def test_independent_dns_without_system_bootstrap(self):
        node = {'config': dict(server='edge.invalid', type='socks5', port=443)}
        with patch('socket.getaddrinfo', side_effect=AssertionError('系统 DNS')):
            m = json.loads(routes.payload(node, 12345, 'LAN'))
            x = json.loads(routes.xray_body(node, 12345, 'LAN'))
        expected = ['https://1.12.12.12/dns-query', 'https://223.5.5.5/dns-query']
        self.assertEqual(m['dns']['proxy-server-nameserver'], expected)
        self.assertEqual(m['dns']['nameserver'], expected)
        self.assertEqual(m['proxies'][0]['server'], 'edge.invalid')
        self.assertEqual(m['rules'], ['MATCH,REJECT'])
        tls = dict(server='edge.invalid', type='hysteria2', port=443, sni='site.invalid')
        self.assertEqual(json.loads(routes.payload({'config': tls}, 12345, 'LAN'))['proxies'][0]['sni'], 'site.invalid')
        self.assertEqual(x['dns']['servers'], expected)
        self.assertFalse(x['log']['dnsLog'])
        self.assertEqual(x['outbounds'][2]['streamSettings']['sockopt']['domainStrategy'], 'ForceIPv4')

    def test_invalid_resolvers_are_not_used(self):
        for url in ('http://1.1.1.1/dns-query', 'https://localhost/dns-query', 'https://127.0.0.1/dns-query',
                    'https://192.168.0.1/dns-query', 'https://224.0.0.1/dns-query', 'https://8.8.8.8/dns-query?q=1'):
            with self.subTest(url=url), self.assertRaises(Problem):
                dns_policy.policy(dict(mode='custom', servers=[url]))

    def test_resolver_failures_are_not_cached_as_missing(self):
        servers = ('https://1.12.12.12/dns-query', 'https://223.5.5.5/dns-query')
        node = dict(source='one', config=dict(server='node.invalid'))
        cache = dns_policy.NegativeCache()
        with patch('dns_policy.query', side_effect=['NXDOMAIN', '连接超时', 'NXDOMAIN', 'NXDOMAIN']) as query:
            self.assertFalse(cache.missing(node, servers, 'LAN', verify=True))
            self.assertTrue(cache.missing(node, servers, 'LAN', verify=True))
            self.assertTrue(cache.missing(node, servers, 'LAN'))
            self.assertFalse(cache.missing(dict(node, source='two'), servers, 'LAN'))
            self.assertFalse(cache.missing(node, servers[:1], 'LAN'))
            self.assertEqual(query.call_count, 4)

    def test_reconnected_requests_do_not_count_as_reused(self):
        output = b'204 1 0.551 0\n204 1 0.307 0\n204 1 0.305 0\n'
        with patch('routes.subprocess.run', return_value=Mock(returncode=0, stdout=output, stderr=b'')):
            self.assertEqual(routes.latency(12345), dict(ok=True, first=551, ms=None, samples=0))

    def test_exit_address_is_validated(self):
        trace = b'loc=HK\nip=203.0.113.1\n'
        with patch('routes.subprocess.run', return_value=Mock(returncode=0, stdout=trace)) as run:
            result = routes.probe(12345)
            self.assertEqual((result['ip'], result['country']), ('203.0.113.1', 'HK'))
            run.return_value.stdout = b'loc=HK\nip=example.invalid\n'
            self.assertEqual(routes.probe(12345)['ip'], '')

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
