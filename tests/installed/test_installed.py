"""Builds and installs the collection, then drives it through the real Ansible commands and SDK."""
import json
import os
import pathlib
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[1]
BIN = pathlib.Path(sys.executable).parent
IDS = [f'00000000-0000-4000-8000-{n:012d}' for n in range(9)]
ZRH, WDC = 'zrh.cloudsigma.com/api/2.0/', 'wdc.alpha3cloud.com/api/2.0/'


def server(index, name, status='running', nics=(), meta=None):
    runtime = {'nics': [{'interface_type': kind, 'ip_v4': {'uuid': ip}, 'ip_v6': None} for kind, ip in nics]}
    return {'uuid': IDS[index], 'name': name, 'status': status, 'vnc_password': 'VNC-SECRET', 'owner': {'uuid': IDS[8]},
            'meta': {'cloudinit-user-data': 'USERDATA-SECRET', 'role': 'db', **(meta or {})},
            'runtime': runtime if status == 'running' else None}


def tag(index, name, *servers):
    return {'uuid': IDS[index], 'name': name, 'resources': [{'res_type': 'servers', 'uuid': IDS[s]} for s in servers]
            + [{'res_type': 'drives', 'uuid': IDS[7]}]}


def plain(value):
    """ansible-inventory --list marks untrusted strings this way. Playbooks see ordinary strings."""
    return value['__ansible_unsafe'] if set(value) == {'__ansible_unsafe'} else value


class Installed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = cls.root = pathlib.Path(cls.tmp.name)
        env = cls.env = {'PATH': f'{BIN}:/usr/bin:/bin', 'HOME': str(root), 'LANG': 'C.UTF-8', 'ANSIBLE_HOME': str(root / 'home'),
                         'ANSIBLE_COLLECTIONS_PATH': str(root / 'install'), 'ANSIBLE_NOCOLOR': '1'}
        run = lambda *a: subprocess.run([BIN / a[0], *a[1:]], env=env, cwd=root, check=True, capture_output=True, text=True)
        run('ansible-galaxy', 'collection', 'build', str(REPO), '--output-path', str(root / 'build'))
        cls.artifact, = (root / 'build').glob('*.tar.gz')
        run('ansible-galaxy', 'collection', 'install', str(cls.artifact), '--offline', '-p', str(root / 'install'))

    def setUp(self):
        work = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(work.cleanup)
        self.dir = pathlib.Path(work.name)
        self.scenario = {'page_cap': 2, 'logins': ['user@example.com:PASSWORD-SECRET', 'other@example.com:PASSWORD-SECRET'], 'routes': {
            ZRH + 'servers/detail/': [
                server(0, 'web', nics=[('public', '192.0.2.10')]),
                server(1, 'web', nics=[('private', '10.0.0.1'), ('public', '192.0.2.11')]),
                server(2, 'no-address'), server(3, 'off', status='stopped'),
                server(4, 'private', nics=[('private', '10.0.0.4')])],
            ZRH + 'tags/': [tag(5, 'web-1', 0, 3), tag(6, 'db', 1)],
            WDC + 'servers/detail/': [server(0, 'web', nics=[('public', '198.51.100.10')])],
            WDC + 'tags/': []}}

    def run_tool(self, tool, *args, config=None, env=None, locations=('zrh', 'wdc')):
        (self.dir / 'scenario.json').write_text(json.dumps(self.scenario))
        source = self.dir / 'test.cloudsigma.yml'
        source.write_text(json.dumps({'plugin': 'cloudsigma.cloudsigma.servers', 'locations': list(locations), **(config or {})}))
        log = self.dir / 'requests.log'
        log.write_text('')
        result = subprocess.run([BIN / tool, '-i', str(source), *args], cwd=self.dir, capture_output=True, text=True, env={
            **self.env, 'PYTHONPATH': str(HERE / 'fake_api'), 'FAKE_CLOUDSIGMA_LOG': str(log),
            'FAKE_CLOUDSIGMA_SCENARIO': str(self.dir / 'scenario.json'), 'CLOUDSIGMA_USERNAME': 'user@example.com',
            'CLOUDSIGMA_PASSWORD': 'PASSWORD-SECRET', 'ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED': 'true', **(env or {})})
        self.requests = log.read_text().splitlines()
        for secret in ('PASSWORD-SECRET', 'VNC-SECRET', 'USERDATA-SECRET', 'PRIVATE-RESPONSE-BODY'):
            self.assertNotIn(secret, result.stdout + result.stderr)
        return result

    def inventory(self, *args, **kwargs):
        result = self.run_tool('ansible-inventory', '--list', *args, **kwargs)
        self.assertEqual(0, result.returncode, result.stderr)
        data = json.loads(result.stdout, object_hook=plain)
        return data['_meta']['hostvars'], data, result

    def test_artifact_contains_only_the_collection(self):
        with tarfile.open(self.artifact) as tar:
            names = {n for n in tar.getnames() if pathlib.PurePath(n).suffix}
        self.assertEqual({'MANIFEST.json', 'FILES.json', 'README.md', 'meta/runtime.yml',
                          'plugins/inventory/servers.py', 'plugins/modules/tag.py'}, names)

    def test_documentation_renders(self):
        result = subprocess.run([BIN / 'ansible-doc', '-t', 'inventory', 'cloudsigma.cloudsigma.servers'],
                                env=self.env, capture_output=True, text=True, check=True)
        self.assertIn('address_preference', result.stdout)

    def test_hosts_groups_and_addresses(self):
        hosts, data, _ = self.inventory()
        z = [f'zrh_{i}' for i in IDS]
        self.assertEqual({z[0], z[1], z[2], z[4], f'wdc_{IDS[0]}'}, set(hosts))
        self.assertEqual('192.0.2.10', hosts[z[0]]['ansible_host'])
        self.assertEqual('192.0.2.11', hosts[z[1]]['ansible_host'])
        self.assertEqual('198.51.100.10', hosts[f'wdc_{IDS[0]}']['ansible_host'])
        self.assertNotIn('ansible_host', hosts[z[2]])
        self.assertNotIn('ansible_host', hosts[z[4]])
        self.assertEqual(['web-1'], hosts[z[0]]['cloudsigma_tags'])
        self.assertEqual([z[0]], data['tag_web_1']['hosts'])
        self.assertEqual([f'wdc_{IDS[0]}'], data['location_wdc']['hosts'])
        self.assertEqual({}, hosts[z[0]]['cloudsigma_metadata'])
        self.assertEqual({'zrh.cloudsigma.com', 'wdc.alpha3cloud.com'}, {r.split('/')[2] for r in self.requests})
        self.assertEqual(3, sum(r.endswith('zrh.cloudsigma.com/api/2.0/servers/detail/') for r in self.requests))

    def test_filters_and_constructed_options(self):
        hosts, data, _ = self.inventory(locations=['zrh'], env={'RUN_TAG': 'web-1'}, config={
            'tags': ["{{ lookup('env', 'RUN_TAG') }}"], 'statuses': ['running', 'stopped'], 'metadata_keys': ['role'],
            'compose': {'label': "cloudsigma_name ~ '-x'"}, 'keyed_groups': [{'key': 'cloudsigma_status', 'prefix': 'status'}]})
        self.assertEqual({f'zrh_{IDS[0]}', f'zrh_{IDS[3]}'}, set(hosts))
        self.assertEqual({'role': 'db'}, hosts[f'zrh_{IDS[0]}']['cloudsigma_metadata'])
        self.assertEqual('web-x', hosts[f'zrh_{IDS[0]}']['label'])
        self.assertEqual([f'zrh_{IDS[3]}'], data['status_stopped']['hosts'])

    def test_private_address_preference(self):
        hosts, _, _ = self.inventory(locations=['zrh'], config={'address_preference': ['private_ipv4', 'public_ipv4']})
        self.assertEqual(['192.0.2.10', '10.0.0.1', '10.0.0.4'], [hosts[f'zrh_{IDS[i]}']['ansible_host'] for i in (0, 1, 4)])

    def test_expected_profiles_are_checked_before_using_cache(self):
        def profile(key):
            return {'status': 200, 'body': json.dumps({'uuid': key, 'email': 'PRIVATE-RESPONSE-BODY'})}

        routes = self.scenario['routes']
        routes[ZRH + 'profile/'], routes[WDC + 'profile/'] = profile(IDS[5]), profile(IDS[6])
        config = {'cache': True, 'cache_plugin': 'ansible.builtin.jsonfile', 'cache_connection': str(self.dir / 'cache'),
                  'account_uuids': {'zrh': IDS[5], 'wdc': IDS[6]}}
        first, _, _ = self.inventory(config=config)
        host = first[f'zrh_{IDS[5]}_{IDS[0]}']
        self.assertEqual(IDS[5], host['cloudsigma_profile_uuid'])
        self.assertEqual(IDS[8], host['cloudsigma_account_uuid'])  # owner of a shared server
        self.assertIn(f'wdc_{IDS[6]}_{IDS[0]}', first)
        second, _, _ = self.inventory(config=config)
        self.assertEqual(first, second)
        self.assertCountEqual(['GET https://' + endpoint + 'profile/' for endpoint in (ZRH, WDC)], self.requests)
        routes[WDC + 'profile/'] = profile(IDS[7])
        result = self.run_tool('ansible-inventory', '--list', config=config)
        self.assertNotEqual(0, result.returncode)
        self.assertIn('login profile does not match', ' '.join(result.stderr.split()))
        self.assertTrue(all(r.endswith('/profile/') for r in self.requests))
        routes[WDC + 'servers/detail/'] = [server(1, 'other')]
        changed, _, _ = self.inventory(config={**config, 'account_uuids': {'zrh': IDS[5], 'wdc': IDS[7]}})
        self.assertIn(f'wdc_{IDS[7]}_{IDS[1]}', changed)
        self.assertTrue(any(r.endswith('/servers/detail/') for r in self.requests))
        for file in (self.dir / 'cache').iterdir():
            self.assertNotIn('PRIVATE-RESPONSE-BODY', file.read_text())

    def test_duplicate_source_does_not_overwrite_or_partially_add_hosts(self):
        other = self.dir / 'other.cloudsigma.yml'
        other.write_text(json.dumps({'plugin': 'cloudsigma.cloudsigma.servers', 'locations': ['wdc']}))
        result = self.run_tool('ansible-inventory', '--list', '-i', str(other))
        self.assertNotEqual(0, result.returncode)
        self.assertIn('duplicate inventory host', ' '.join(result.stderr.split()))
        other.write_text(json.dumps({'plugin': 'cloudsigma.cloudsigma.servers', 'locations': ['zrh', 'wdc']}))
        hosts, _, _ = self.inventory('-i', str(other), locations=['wdc'], env={'ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED': 'false'})
        self.assertEqual([f'wdc_{IDS[0]}'], list(hosts))

    def test_required_hosts_and_bounded_cache(self):
        hosts, _, _ = self.inventory(config={'tags': ['no-match']})
        self.assertEqual({}, hosts)
        result = self.run_tool('ansible-inventory', '--list', config={'tags': ['no-match'], 'require_hosts': True})
        self.assertNotEqual(0, result.returncode)
        self.assertIn('no CloudSigma servers matched', ' '.join(result.stderr.split()))
        for opts in ({'cache': True, 'cache_timeout': 0}, {'account_uuids': {'zrh': IDS[8]}}):
            with self.subTest(options=opts):
                self.assertNotEqual(0, self.run_tool('ansible-inventory', '--list', config=opts).returncode)
                self.assertEqual([], self.requests)

    def test_one_failed_location_adds_no_hosts(self):
        self.scenario['routes'][WDC + 'tags/'] = {'status': 500, 'body': 'PRIVATE-RESPONSE-BODY'}
        result = self.run_tool('ansible-inventory', '--list')
        self.assertNotEqual(0, result.returncode)
        self.assertIn("location 'wdc' could not be read (ServerError, HTTP 500)", ' '.join(result.stderr.split()))
        hosts, _, result = self.inventory(env={'ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED': 'false'})
        self.assertEqual({}, hosts)

    def test_bad_login_and_configuration_are_refused(self):
        self.assertNotEqual(0, self.run_tool('ansible-inventory', '--list', env={'CLOUDSIGMA_USERNAME': 'x@example.com'}).returncode)
        for config in ({'locations': ['mars']}, {'endpoints': {'zrh': 'https://example.com/api/2.0/'}},
                       {'metadata_keys': ['cloudinit-user-data']}, {'address_preference': ['guess']}):
            with self.subTest(config=config):
                self.assertNotEqual(0, self.run_tool('ansible-inventory', '--list', config=config).returncode)
                self.assertEqual([], self.requests)
        self.assertNotEqual(0, self.run_tool('ansible-inventory', '--list', env={'CLOUDSIGMA_PASSWORD': ''}).returncode)
        self.assertEqual([], self.requests)

    def test_cache_is_scoped_and_holds_no_secrets(self):
        config = {'cache': True, 'cache_plugin': 'ansible.builtin.jsonfile', 'cache_connection': str(self.dir / 'cache')}
        first, _, _ = self.inventory(config=config)
        self.assertTrue(self.requests)
        second, _, _ = self.inventory(config=config)
        self.assertEqual((first, []), (second, self.requests))
        self.inventory(config={**config, 'tags': ['db']})
        self.assertEqual([], self.requests)
        self.inventory(config=config, env={'CLOUDSIGMA_USERNAME': 'other@example.com'})
        self.assertTrue(self.requests)
        self.inventory('--flush-cache', config=config)
        self.assertTrue(self.requests)
        files = [f.read_text() for f in (self.dir / 'cache').iterdir()]
        self.assertEqual(2, len(files))
        for text in files:
            for secret in ('SECRET', 'example.com'):
                self.assertNotIn(secret, text)

    def test_playbooks_see_ordinary_strings(self):
        play = self.dir / 'play.yml'
        play.write_text(json.dumps([{'hosts': 'tag_web_1', 'gather_facts': False, 'connection': 'local', 'tasks': [
            {'ansible.builtin.assert': {'that': ["ansible_host == '192.0.2.10'", "cloudsigma_tags == ['web-1']",
                                                 "cloudsigma_metadata.role == 'db'"]}}]}]))
        result = self.run_tool('ansible-playbook', str(play), locations=['zrh'], config={'metadata_keys': ['role']})
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn('ok=1', result.stdout)

    def test_api_text_is_never_run_as_a_template(self):
        marker = self.dir / 'executed'
        hostile = "{{ lookup('ansible.builtin.pipe', 'touch %s') }}" % marker
        self.scenario['routes'][ZRH + 'servers/detail/'] = [server(0, hostile, nics=[('public', '192.0.2.10')], meta={'role': hostile})]
        self.scenario['routes'][ZRH + 'tags/'] = [tag(5, hostile, 0)]
        play = self.dir / 'play.yml'
        play.write_text(json.dumps([{'hosts': 'all', 'gather_facts': False, 'connection': 'local', 'tasks': [
            {'ansible.builtin.debug': {'msg': '{{ cloudsigma_name }} {{ cloudsigma_tags }} {{ cloudsigma_metadata }}'}},
            {'ansible.builtin.assert': {'that': ['cloudsigma_name is search("lookup")']}}]}]))
        cache = {'cache': True, 'cache_plugin': 'ansible.builtin.jsonfile', 'cache_connection': str(self.dir / 'cache')}
        for _ in range(2):  # Second run reads the same text back from the cache.
            result = self.run_tool('ansible-playbook', str(play), locations=['zrh'], config={'metadata_keys': ['role'], **cache})
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertFalse(marker.exists())


if __name__ == '__main__':
    unittest.main()
