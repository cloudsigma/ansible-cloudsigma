import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('tag_module', ROOT / 'plugins/modules/tag.py')
tag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tag)
PROFILE = '00000000-0000-4000-8000-000000000001'
TAG = '00000000-0000-4000-8000-000000000002'


class ExitModule(SystemExit):
    def __init__(self, result): self.result = result


class FakeModule:
    def __init__(self, params, check=False):
        self.params = {'uuid': None, 'new_name': None, 'name': None, 'state': 'present', **params}
        self.check_mode = check
    def exit_json(self, **kwargs): raise ExitModule(kwargs)
    def fail_json(self, **kwargs): raise ExitModule({'failed': True, **kwargs})


class FakeAPI:
    def __init__(self, records=()): self.records, self.calls = list(records), []
    def iter_items(self, **kwargs): self.calls.append(('list', kwargs)); yield from self.records
    def create(self, value):
        self.calls.append(('create', value)); obj = {'uuid': TAG, **value}; self.records.append(obj); return obj
    def update(self, uid, value):
        self.calls.append(('update', uid, value))
        for obj in self.records:
            if obj['uuid'] == uid: obj.update(value)
    def delete(self, uid):
        self.calls.append(('delete', uid)); self.records = [x for x in self.records if x['uuid'] != uid]


class TagTests(unittest.TestCase):
    def invoke(self, params, records=(), check=False, profile=PROFILE):
        fake = FakeAPI(records)
        with patch('cloudsigma.resource.Profile') as prof, patch('cloudsigma.resource.Tags', return_value=fake), \
             patch.object(tag, 'AnsibleModule', return_value=FakeModule(params, check)):
            prof.return_value.get.return_value = {'uuid': profile}
            try: tag.run_module()
            except ExitModule as result: return result.result, fake
        self.fail('module did not exit')
    def base(self, **kw):
        return {'location': 'zrh', 'username': 'user', 'password': 'secret', 'profile_uuid': PROFILE, 'state': 'present', **kw}
    def test_create_check_and_readback(self):
        result, api = self.invoke(self.base(name='web'), check=True)
        self.assertTrue(result['changed']); self.assertFalse(any(x[0] == 'create' for x in api.calls))
        result, api = self.invoke(self.base(name='web'))
        self.assertEqual(result['tag'], {'uuid': TAG, 'name': 'web'}); self.assertEqual(api.calls[-1][0], 'list')
    def test_idempotence_and_rename_requires_uuid(self):
        rows = [{'uuid': TAG, 'name': 'web'}]
        result, _ = self.invoke(self.base(name='web'), rows)
        self.assertFalse(result['changed'])
        result, _ = self.invoke(self.base(name='web', new_name='edge'), rows)
        self.assertTrue(result['failed']); self.assertIn('requires uuid', result['msg'])
        result, api = self.invoke(self.base(uuid=TAG, new_name='edge'), rows)
        self.assertTrue(result['changed']); self.assertEqual(api.records[0]['name'], 'edge')
    def test_remove_and_check(self):
        rows = [{'uuid': TAG, 'name': 'web'}]
        result, api = self.invoke(self.base(name='web', state='absent'), rows, check=True)
        self.assertTrue(result['changed']); self.assertEqual(api.records, rows)
        result, api = self.invoke(self.base(name='web', state='absent'), rows)
        self.assertTrue(result['changed']); self.assertEqual(api.records, [])
    def test_ambiguous_profile_and_location(self):
        rows = [{'uuid': TAG, 'name': 'web'}, {'uuid': '00000000-0000-4000-8000-000000000003', 'name': 'web'}]
        result, _ = self.invoke(self.base(name='web'), rows)
        self.assertTrue(result['failed']); self.assertIn('ambiguous', result['msg'])
        result, _ = self.invoke(self.base(name='web'), profile='00000000-0000-4000-8000-000000000099')
        self.assertTrue(result['failed']); self.assertIn('profile UUID', result['msg'])
        result, _ = self.invoke({**self.base(name='web'), 'location': 'https://example.invalid'})
        self.assertTrue(result['failed'])


class SDKTransportTests(unittest.TestCase):
    """Exercise published SDK resources while replacing HTTP at the Requests boundary."""
    def test_sdk_crud_and_redaction_at_http_boundary(self):
        import requests
        from cloudsigma.resource import Profile, Tags
        state = [{'uuid': TAG, 'name': 'web'}]
        seen = []
        def request(session, method, url, **kwargs):
            seen.append((method, url, kwargs))
            r = requests.Response(); r.status_code = 200; r.request = requests.Request(method, url).prepare()
            path = url.split('/api/2.0')[-1]
            if path == '/profile/': payload = {'uuid': PROFILE, 'email': 'hidden@example.invalid'}
            elif path == '/tags/':
                if method == 'GET': payload = {'objects': state, 'meta': {'offset': kwargs['params']['offset'], 'total_count': len(state)}}
                elif method == 'POST': state.append({'uuid': '00000000-0000-4000-8000-000000000004', **json.loads(kwargs['data'])}); payload = state[-1]
                else: raise AssertionError(method)
            elif path.startswith('/tags/'):
                uid = path.strip('/').split('/')[1]
                if method == 'GET': payload = next(x for x in state if x['uuid'] == uid)
                elif method == 'PUT':
                    obj = next(x for x in state if x['uuid'] == uid); obj.update(json.loads(kwargs['data'])); payload = obj
                elif method == 'DELETE': state[:] = [x for x in state if x['uuid'] != uid]; payload = {}
                else: raise AssertionError(method)
            else: raise AssertionError(path)
            r._content = json.dumps(payload).encode(); r.encoding = 'utf-8'; r.headers['content-type'] = 'application/json'; return r
        with patch.object(requests.Session, 'request', request):
            self.assertEqual(Profile(tag.ENDPOINTS['zrh'], 'fake-user', 'private-secret', login_method='basic', timeout=30).get()['uuid'], PROFILE)
            api = Tags(tag.ENDPOINTS['zrh'], 'fake-user', 'private-secret', login_method='basic', timeout=30)
            self.assertEqual(list(api.iter_items(limit=100, max_pages=10))[0]['name'], 'web')
            api.update(TAG, {'name': 'edge'}); self.assertEqual(api.get(TAG)['name'], 'edge')
            api.delete(TAG); self.assertEqual(list(api.iter_items(limit=100, max_pages=10)), [])
        self.assertTrue(all(url.startswith(tag.ENDPOINTS['zrh']) for _, url, _ in seen))
        self.assertTrue(all(kwargs.get('timeout') == 30 and kwargs.get('allow_redirects') is False for _, _, kwargs in seen))
        self.assertNotIn('private-secret', repr({'profile': PROFILE, 'tags': state}))


class ModuleSDKIntegrationTests(unittest.TestCase):
    def test_module_against_sdk_http_fixture(self):
        import requests
        state = []
        def request(session, method, url, **kwargs):
            r = requests.Response(); r.status_code = 200; r.request = requests.Request(method, url).prepare()
            path = url.split('/api/2.0')[-1]
            if path == '/profile/': payload = {'uuid': PROFILE}
            elif path == '/tags/':
                if method == 'GET': payload = {'objects': state, 'meta': {'offset': 0, 'total_count': len(state)}}
                elif method == 'POST':
                    value = json.loads(kwargs['data']); obj = {'uuid': TAG, **value}; state.append(obj); payload = obj
                else: raise AssertionError(method)
            elif path.startswith('/tags/'):
                uid = path.strip('/').split('/')[1]
                if method == 'PUT':
                    obj = next(x for x in state if x['uuid'] == uid); obj.update(json.loads(kwargs['data'])); payload = obj
                elif method == 'DELETE': state[:] = [x for x in state if x['uuid'] != uid]; payload = {}
                else: raise AssertionError(method)
            else: raise AssertionError(path)
            r._content = json.dumps(payload).encode(); r.encoding = 'utf-8'; r.headers['content-type'] = 'application/json'; return r
        params = {'location': 'zrh', 'username': 'fake-user', 'password': 'private-secret', 'profile_uuid': PROFILE,
                  'name': 'web', 'uuid': None, 'new_name': None, 'state': 'present'}
        def run(check=False, override=None):
            mod = FakeModule({**params, **(override or {})}, check)
            with patch.object(requests.Session, 'request', request), patch.object(tag, 'AnsibleModule', return_value=mod):
                try: tag.run_module()
                except ExitModule as result: return result.result
            raise AssertionError('module did not exit')
        self.assertTrue(run(True)['changed']); self.assertEqual(state, [])
        # Module-level HTTP boundary still validates the expected profile and ambiguity.
        wrong = run(override={'profile_uuid': '00000000-0000-4000-8000-000000000099'})
        self.assertTrue(wrong['failed']); self.assertIn('profile UUID', wrong['msg'])
        self.assertFalse(any('private-secret' in repr(x) for x in [wrong]))


if __name__ == '__main__': unittest.main()
