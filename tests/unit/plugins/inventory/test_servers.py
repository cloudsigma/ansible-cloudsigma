import unittest

from ansible.errors import AnsibleParserError

from plugins.inventory import servers as plugin

UUIDS = [f'00000000-0000-4000-8000-{n:012d}' for n in range(5)]


class Client:
    def __init__(self, *pages):
        self.pages = pages

    def iter_pages(self, **kwargs):
        for total, uuids in self.pages:
            yield {'meta': {'total_count': total}, 'objects': [{'uuid': u} for u in uuids]}


def nic(kind='public', v4=None, v6=None):
    return {'interface_type': kind, 'ip_v4': v4 and {'uuid': v4}, 'ip_v6': v6 and {'uuid': v6}}


class Collections(unittest.TestCase):
    def test_refuses_missing_and_truncated_pages(self):
        for pages in ([], [(2, UUIDS[:1])]):
            with self.subTest(pages=pages), self.assertRaises(plugin.InvalidData):
                plugin.read_collection(Client(*pages))
        self.assertEqual([], plugin.read_collection(Client((0, []))))

    def test_account_scope_requires_a_uuid_per_location(self):
        endpoints = {'zrh': 'one', 'wdc': 'two'}
        for accounts in ({'zrh': UUIDS[0]}, {'zrh': UUIDS[1], 'wdc': 'invalid'}, {'zrh': None, 'wdc': UUIDS[1]}):
            with self.subTest(accounts=accounts), self.assertRaises(AnsibleParserError):
                plugin.account_scope(endpoints, accounts)
        self.assertEqual({}, plugin.account_scope(endpoints, {}))

    def test_reads_all_pages(self):
        self.assertEqual(3, len(plugin.read_collection(Client((3, UUIDS[:2]), (3, UUIDS[2:3])))))

    def test_refuses_inconsistent_collections(self):
        for pages in ([(3, UUIDS[:2]), (4, UUIDS[2:4])], [(2, [UUIDS[0]] * 2)], [(1, ['not-a-uuid'])], [(1, [None])]):
            with self.subTest(pages=pages), self.assertRaises(plugin.InvalidData):
                plugin.read_collection(Client(*pages))

    def test_tags_use_server_associations_and_ignore_non_server_links(self):
        tags = [{'uuid': UUIDS[2], 'name': 'deploy', 'resources': [
            {'uuid': UUIDS[0], 'resource_uri': f'/api/2.0/servers/{UUIDS[0]}/', 'res_type': 'other'},
            {'uuid': UUIDS[1], 'resource_uri': f'/api/2.0/drives/{UUIDS[1]}/', 'res_type': 'servers'}]}]
        servers = [{'uuid': UUIDS[0], 'tags': [{'uuid': UUIDS[2], 'resource_uri': '/api/2.0/tags/'}]},
                   {'uuid': UUIDS[1], 'tags': []}]
        self.assertEqual({UUIDS[0]: {'deploy'}}, plugin.tags_by_server(tags, servers))

    def test_tag_fallback_requires_a_matching_server_link(self):
        tags = [{'uuid': UUIDS[2], 'name': 'deploy', 'resources': [
            {'uuid': UUIDS[0], 'resource_uri': f'/api/2.0/servers/{UUIDS[0]}/', 'res_type': 'other'},
            {'uuid': UUIDS[1], 'resource_uri': f'/api/2.0/drives/{UUIDS[1]}/', 'res_type': 'servers'}]}]
        servers = [{'uuid': UUIDS[0]}, {'uuid': UUIDS[1]}]
        self.assertEqual({UUIDS[0]: {'deploy'}}, plugin.tags_by_server(tags, servers))

    def test_explicit_empty_server_tags_override_stale_reverse_links(self):
        tags = [{'uuid': UUIDS[2], 'name': 'stale', 'resources': [
            {'uuid': UUIDS[0], 'resource_uri': f'/api/2.0/servers/{UUIDS[0]}/', 'res_type': 'servers'}]}]
        servers = [{'uuid': UUIDS[0], 'tags': []}, {'uuid': UUIDS[1]}]
        self.assertEqual({}, plugin.tags_by_server(tags, servers))

    def test_tag_associations_refuse_unknown_ids_and_malformed_server_uris(self):
        for tags, servers in (
            ([{'uuid': UUIDS[2], 'name': 'x', 'resources': []}], [{'uuid': UUIDS[0], 'tags': [{'uuid': UUIDS[3]}]}]),
            ([{'uuid': UUIDS[2], 'name': 'x', 'resources': [{'uuid': UUIDS[0], 'resource_uri': '/api/2.0/servers/bad/'}]}], [{'uuid': UUIDS[0]}]),
        ):
            with self.subTest(tags=tags, servers=servers), self.assertRaises(plugin.InvalidData):
                plugin.tags_by_server(tags, servers)


class Addresses(unittest.TestCase):
    def test_every_interface_is_considered(self):
        found = plugin.project_addresses({'runtime': {'nics': [
            nic('private', v4='10.0.0.5'), nic(v4='192.0.2.7', v6='2001:db8::7'), nic(v4='192.0.2.7')]}})
        self.assertEqual({'public_ipv4': ['192.0.2.7'], 'public_ipv6': ['2001:db8::7'],
                          'private_ipv4': ['10.0.0.5'], 'private_ipv6': []}, found)

    def test_missing_runtime(self):
        for server in ({}, {'runtime': None}, {'runtime': {'nics': []}}, {'runtime': {'nics': [nic()]}}):
            self.assertFalse(any(plugin.project_addresses(server).values()))

    def test_malformed_addresses_are_refused(self):
        for bad in (nic(v4='nope'), nic(v4='2001:db8::7'), nic(v6='192.0.2.7'), nic('other', v4='192.0.2.7')):
            with self.subTest(nic=bad), self.assertRaises(plugin.InvalidData):
                plugin.project_addresses({'runtime': {'nics': [bad]}})


class Endpoints(unittest.TestCase):
    def test_partner_locations_use_partner_domains(self):
        self.assertEqual({'wdc': 'https://wdc.alpha3cloud.com/api/2.0/', 'ruh': 'https://ruh.cld.v2.sa/api/2.0/'},
                         plugin.resolve_endpoints(['wdc', 'ruh'], {}))

    def test_custom_endpoint(self):
        url = 'https://cloud.example.com/api/2.0/'
        self.assertEqual({'lab': url}, plugin.resolve_endpoints(['lab'], {'lab': url}))

    def test_refusals(self):
        good = 'https://cloud.example.com/api/2.0/'
        for locations, custom in (([], {}), (['zrh', 'zrh'], {}), (['nowhere'], {}), (['ZRH'], {}),
                                  (['zrh'], {'zrh': good}), (['lab'], {'lab': good.replace('https', 'http')}),
                                  (['lab'], {'lab': 'https://user:pw@example.com/api/2.0/'}),
                                  (['lab'], {'lab': good + '?x=1'}), (['lab'], {'lab': 'https://example.com/'}),
                                  (['lab'], {'lab': None}), (['a/b'], {'a/b': good})):
            with self.subTest(locations=locations, custom=custom), self.assertRaises(AnsibleParserError):
                plugin.resolve_endpoints(locations, custom)


if __name__ == '__main__':
    unittest.main()
