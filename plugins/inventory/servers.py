# Copyright: CloudSigma
# GNU General Public License v3.0 (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)
from __future__ import annotations

DOCUMENTATION = r"""
name: servers
short_description: CloudSigma server inventory
version_added: 1.0.0
author: CloudSigma (@cloudsigma)
description:
  - Builds an inventory of CloudSigma servers from one or more cloud locations.
  - Every location is read completely before any host is added. If one location fails, no hosts are added.
  - The configuration file name must end in C(cloudsigma.yml) or C(cloudsigma.yaml).
requirements:
  - cloudsigma >= 3.1.3
notes:
  - By default Ansible only warns when an inventory source fails. Set C(ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED=true)
    to stop instead of continuing without these hosts.
  - VNC passwords and cloud-init user data are never added to the inventory or its cache.
extends_documentation_fragment:
  - constructed
  - inventory_cache
options:
  plugin:
    description: Identifies this plugin.
    type: str
    required: true
    choices: [cloudsigma.cloudsigma.servers]
  username:
    description: CloudSigma account email.
    type: str
    env:
      - name: CLOUDSIGMA_USERNAME
  password:
    description: CloudSigma account password.
    type: str
    env:
      - name: CLOUDSIGMA_PASSWORD
  locations:
    description:
      - Location codes to read, such as V(zrh) or V(wdc).
      - The same credentials are sent to every location listed.
    type: list
    elements: str
    required: true
  account_uuids:
    description:
      - Optional mapping from every requested location to its expected login profile UUID.
      - Checks the authenticated profile even on cache hits and includes its UUID in host names.
      - Use this when combining accounts. A shared server's owner can differ from the login profile.
    type: dict
    default: {}
  require_hosts:
    description: Fail if no server matches the status and tag filters.
    type: bool
    default: false
  endpoints:
    description:
      - API endpoints for locations this plugin does not know, as a mapping of location code to HTTPS URL.
      - Credentials are sent to these endpoints. Built-in locations cannot be redirected.
    type: dict
    default: {}
  statuses:
    description: Only include servers in one of these states.
    type: list
    elements: str
    default: [running]
  tags:
    description: Only include servers with at least one of these exact tag names. An empty list includes all servers.
    type: list
    elements: str
    default: []
  address_preference:
    description:
      - Order in which addresses are considered for C(ansible_host).
      - Only addresses reported by the API are used. A server without a match is included without C(ansible_host).
    type: list
    elements: str
    choices: [public_ipv4, public_ipv6, private_ipv4, private_ipv6]
    default: [public_ipv4, public_ipv6]
  metadata_keys:
    description: Server metadata keys to expose in C(cloudsigma_metadata). No metadata is exposed by default.
    type: list
    elements: str
    default: []
"""

EXAMPLES = r"""
# inventory/production.cloudsigma.yml
plugin: cloudsigma.cloudsigma.servers
locations:
  - zrh
  - wdc
tags:
  - web
keyed_groups:
  - key: cloudsigma_status
    prefix: status
"""

import hashlib
import ipaddress
import json
import re
import uuid
from urllib.parse import urlsplit

from ansible.errors import AnsibleParserError
from ansible.plugins.inventory import BaseInventoryPlugin, Cacheable, Constructable

# Published at https://docs.cloudsigma.com/en/latest/general.html#api-endpoint
# and by the public locations API. Several locations are partner domains.
ENDPOINTS = {
    'cai': 'https://cai.cloudadore.com/api/2.0/',
    'crk': 'https://crk.cloudsigma.com/api/2.0/',
    'dub': 'https://ec.servecentric.com/api/2.0/',
    'dus': 'https://dus.cloudsigma.com/api/2.0/',
    'fra': 'https://fra.cloudsigma.com/api/2.0/',
    'gbe': 'https://cloud.mascom.bw/api/2.0/',
    'gbe2': 'https://clouddr.mascom.bw/api/2.0/',
    'gva': 'https://gva.cloudsigma.com/api/2.0/',
    'jhb': 'https://jhb.cloudsigma.com/api/2.0/',
    'mnl': 'https://mnl.cloudsigma.com/api/2.0/',
    'mnl2': 'https://mnl2.cloudsigma.com/api/2.0/',
    'mty': 'https://mty.stratospherecloud.com/api/2.0/',
    'per': 'https://per.cloudsigma.com/api/2.0/',
    'pom': 'https://kumulcloud.com.pg/api/2.0/',
    'ruh': 'https://ruh.cld.v2.sa/api/2.0/',
    'tyo': 'https://tyo.cloudsigma.com/api/2.0/',
    'wdc': 'https://wdc.alpha3cloud.com/api/2.0/',
    'zrh': 'https://zrh.cloudsigma.com/api/2.0/',
}
PAGE_SIZE = 100
MAX_PAGES = 1000
SECRET_METADATA = ('cloudinit-user-data',)


class InvalidData(Exception):
    """The API answered with data that cannot be used. Messages are safe to show."""


def resolve_endpoints(locations, custom):
    """Map each requested location code to a trusted HTTPS endpoint."""
    known = dict(ENDPOINTS)
    for code, url in custom.items():
        if not isinstance(code, str) or not re.fullmatch(r'[a-z0-9]+(-[a-z0-9]+)*', code):
            raise AnsibleParserError('endpoints: location codes must be lowercase letters, digits and hyphens')
        if code in ENDPOINTS:
            raise AnsibleParserError(f"endpoints: built-in location '{code}' cannot be redirected")
        parts = urlsplit(url) if isinstance(url, str) else None
        if (parts is None or parts.scheme != 'https' or not parts.hostname or '@' in parts.netloc
                or parts.path != '/api/2.0/' or parts.query or parts.fragment):
            raise AnsibleParserError(f"endpoints: '{code}' must look like https://host/api/2.0/")
        known[code] = url
    if not locations or len(set(locations)) != len(locations):
        raise AnsibleParserError('locations must list at least one location code, without duplicates')
    unknown = [code for code in locations if code not in known]
    if unknown:
        raise AnsibleParserError(f"unknown location codes: {', '.join(map(str, unknown))}")
    return {code: known[code] for code in locations}


def read_collection(client, detail=False):
    """Read every page, refusing a collection that is inconsistent or changes while it is read."""
    items, total = [], None
    for page in client.iter_pages(limit=PAGE_SIZE, max_pages=MAX_PAGES, detail=detail):
        count = page['meta']['total_count']
        if total not in (None, count):
            raise InvalidData('the list changed while it was being read, try again')
        total = count
        items.extend(page['objects'])
    if total != len(items):
        raise InvalidData('the list is incomplete')
    seen = set()
    for item in items:
        try:
            identity = str(uuid.UUID(item['uuid']))
        except (AttributeError, KeyError, TypeError, ValueError):
            raise InvalidData('an item has no valid UUID') from None
        if identity in seen:
            raise InvalidData('an item was listed twice')
        seen.add(identity)
    return items


def tags_by_server(tags, servers=None):
    """Project tags from the authoritative list, with safe legacy reverse-link fallback."""
    result = {}
    tag_names = {}
    require_tag_uuids = servers is not None and any('tags' in server for server in servers)
    for tag in tags:
        if not isinstance(tag.get('name'), str) or not isinstance(tag.get('resources'), list):
            raise InvalidData('a tag is malformed')
        tag_name = tag['name']
        if require_tag_uuids:
            try:
                tag_uuid = str(uuid.UUID(tag['uuid']))
            except (KeyError, TypeError, ValueError):
                raise InvalidData('a tag is malformed') from None
            if tag_uuid in tag_names:
                raise InvalidData('a tag was listed twice')
            tag_names[tag_uuid] = tag_name
    if require_tag_uuids:
        for server in servers:
            server_id = str(uuid.UUID(server['uuid']))
            if 'tags' in server:
                attached = server['tags']
                if not isinstance(attached, list):
                    raise InvalidData('a server tag association is malformed')
                names = set()
                for association in attached:
                    if not isinstance(association, dict):
                        raise InvalidData('a server tag association is malformed')
                    try:
                        associated_id = str(uuid.UUID(association['uuid']))
                    except (KeyError, TypeError, ValueError):
                        raise InvalidData('a server tag association is malformed') from None
                    if associated_id not in tag_names:
                        raise InvalidData('a server references an unknown tag')
                    names.add(tag_names[associated_id])
                if names:
                    result[server_id] = names
        server_ids = {str(uuid.UUID(server['uuid'])) for server in servers}
    else:
        server_ids = None if servers is None else {str(uuid.UUID(server['uuid'])) for server in servers}
    reverse = {}
    for tag in tags:
        tag_name = tag['name']
        for link in tag['resources']:
            if not isinstance(link, dict) or not isinstance(link.get('uuid'), str):
                raise InvalidData('a tag is malformed')
            try:
                resource_id = str(uuid.UUID(link['uuid']))
            except (TypeError, ValueError):
                raise InvalidData('a tag is malformed') from None
            uri = link.get('resource_uri')
            if uri is None and link.get('res_type') in ('servers', 'server'):
                if server_ids is None or resource_id in server_ids:
                    reverse.setdefault(resource_id, set()).add(tag_name)
                continue
            if uri is None and not require_tag_uuids:
                continue
            if not isinstance(uri, str):
                raise InvalidData('a tag is malformed')
            canonical_server = re.fullmatch(r'/api/2\.0/servers/([0-9a-fA-F-]{36})/', uri)
            if canonical_server:
                try:
                    uri_id = str(uuid.UUID(canonical_server.group(1)))
                except ValueError:
                    raise InvalidData('a tag is malformed') from None
                if uri_id != resource_id:
                    raise InvalidData('a tag is malformed')
                if server_ids is not None and resource_id in server_ids:
                    reverse.setdefault(resource_id, set()).add(tag_name)
            elif uri.startswith('/api/2.0/servers/'):
                raise InvalidData('a tag is malformed')
            # A present URI is authoritative evidence: don't fall back to res_type,
            # even when the URI is malformed or points at a different resource.
    if servers is None:
        return reverse
    direct_ids = {str(uuid.UUID(server['uuid'])) for server in servers if 'tags' in server}
    for server_id, names in reverse.items():
        if server_id not in direct_ids:
            result.setdefault(server_id, set()).update(names)
    return result


def project_addresses(server):
    """Collect addresses from every runtime NIC, in the order the API reports them."""
    result = {f'{kind}_{family}': [] for kind in ('public', 'private') for family in ('ipv4', 'ipv6')}
    nics = (server.get('runtime') or {}).get('nics') or []
    for nic in nics:
        kind = nic.get('interface_type')
        for field, version in (('ip_v4', 4), ('ip_v6', 6)):
            link = nic.get(field)
            if not link:
                continue
            if kind not in ('public', 'private'):
                raise InvalidData('a network interface has an unknown type')
            try:
                address = ipaddress.ip_address(link['uuid'])
            except (KeyError, TypeError, ValueError):
                raise InvalidData('a server address is malformed') from None
            if address.version != version:
                raise InvalidData('a server address is malformed')
            known = result[f'{kind}_ipv{version}']
            if str(address) not in known:
                known.append(str(address))
    return result


def project_server(location, server, tag_names, metadata_keys):
    """Copy only the fields the inventory needs, so nothing else can reach output or cache."""
    name, status = server.get('name'), server.get('status')
    if not isinstance(name, str) or not isinstance(status, str):
        raise InvalidData('a server is missing its name or status')
    metadata = server.get('meta') or {}
    return {
        'uuid': server['uuid'],
        'name': name,
        'location': location,
        'status': status,
        'account_uuid': (server.get('owner') or {}).get('uuid'),
        'tags': sorted(tag_names),
        'metadata': {key: metadata[key] for key in metadata_keys if key in metadata},
        **project_addresses(server),
    }


def account_scope(endpoints, expected):
    if not expected:
        return {}
    if not isinstance(expected, dict) or set(expected) != set(endpoints):
        raise AnsibleParserError('account_uuids must specify exactly the selected locations')
    try:
        return {location: str(uuid.UUID(value)) for location, value in expected.items()}
    except (AttributeError, TypeError, ValueError):
        raise AnsibleParserError('account_uuids must contain valid profile UUIDs') from None


def check_profile(endpoint, username, password, expected):
    from cloudsigma import resource

    profile = resource.Profile(api_endpoint=endpoint, username=username, password=password, login_method='basic', timeout=30).get()
    if not isinstance(profile, dict) or profile.get('uuid') != expected:
        raise InvalidData('the login profile does not match account_uuids')


def read_location(location, endpoint, username, password, metadata_keys):
    from cloudsigma import resource

    def client(kind):
        # Explicit arguments take precedence over any ~/.cloudsigma.conf.
        return kind(api_endpoint=endpoint, username=username, password=password, login_method='basic', timeout=30)

    servers = read_collection(client(resource.Server), detail=True)
    tags = tags_by_server(read_collection(client(resource.Tags)), servers)
    return [project_server(location, server, tags.get(server['uuid'], ()), metadata_keys) for server in servers]


class InventoryModule(BaseInventoryPlugin, Constructable, Cacheable):
    NAME = 'cloudsigma.cloudsigma.servers'

    def verify_file(self, path):
        return super().verify_file(path) and path.endswith(('cloudsigma.yml', 'cloudsigma.yaml'))

    def parse(self, inventory, loader, path, cache=True):
        super().parse(inventory, loader, path, cache=cache)
        self._read_config_data(path)
        username, password = self._configured('username'), self._configured('password')
        if not username or not password:
            raise AnsibleParserError('set CLOUDSIGMA_USERNAME and CLOUDSIGMA_PASSWORD, or the username and password options')
        endpoints = resolve_endpoints(self._configured('locations'), self._configured('endpoints'))
        accounts = account_scope(endpoints, self._configured('account_uuids'))
        if self.get_option('cache') and self.get_option('cache_timeout') <= 0:
            raise AnsibleParserError('cache_timeout must be positive when caching is enabled')
        metadata_keys = sorted(set(self.get_option('metadata_keys')))
        if set(metadata_keys).intersection(SECRET_METADATA):
            raise AnsibleParserError('metadata_keys: cloud-init user data cannot be exposed')

        # Nothing is added to the inventory until every location has been read.
        servers = self._servers(path, cache, endpoints, username, password, metadata_keys, accounts)
        self._populate(servers, accounts)

    def _configured(self, name):
        """Allow lookups in the configuration file, for example to read a password from a vault."""
        return self.templar.template(self.get_option(name))

    def _servers(self, path, cache, endpoints, username, password, metadata_keys, accounts):
        for location, expected in accounts.items():
            self._read(location, check_profile, endpoints[location], username, password, expected)
        scope = json.dumps([3, username, sorted(endpoints.items()), metadata_keys, sorted(accounts.items())])
        key = f'{self.get_cache_key(path)}_{hashlib.sha256(scope.encode()).hexdigest()[:16]}'
        caching = self.get_option('cache')
        if caching and cache:
            try:
                return self._cache[key]
            except KeyError:
                pass
        servers = []
        for location, endpoint in endpoints.items():
            servers.extend(self._read(location, read_location, location, endpoint, username, password, metadata_keys))
        if caching:
            self._cache[key] = servers
        return servers

    @staticmethod
    def _read(location, operation, *args):
        try:
            return operation(*args)
        except ImportError:
            raise AnsibleParserError("the 'cloudsigma' Python package (3.1.3 or later) is required") from None
        except InvalidData as exc:
            raise AnsibleParserError(f"CloudSigma location '{location}': {exc}. No hosts were added.") from None
        except Exception as exc:
            # SDK errors can carry response bodies, so report only the type and status.
            status = getattr(exc, 'status_code', None)
            reason = type(exc).__name__ + (f', HTTP {status}' if status else '')
            raise AnsibleParserError(f"CloudSigma location '{location}' could not be read ({reason}). No hosts were added.") from None

    def _populate(self, servers, accounts):
        statuses, wanted = set(self.get_option('statuses')), set(self._configured('tags'))
        preference, strict = self.get_option('address_preference'), self.get_option('strict')
        selected = {}
        for server in servers:
            if server['status'] not in statuses or (wanted and not wanted.intersection(server['tags'])):
                continue
            location = server['location']
            prefix = f'{location}_{accounts[location]}' if accounts else location
            host = f"{prefix}_{server['uuid']}"
            if host in selected or self.inventory.get_host(host) is not None:
                raise AnsibleParserError('duplicate inventory host; use account_uuids for separate accounts. No hosts were added.')
            selected[host] = server
        if not selected and self.get_option('require_hosts'):
            raise AnsibleParserError('no CloudSigma servers matched the inventory filters')

        group_tags = {}
        for host, server in selected.items():
            self.inventory.add_host(host)
            if accounts:
                self.inventory.set_variable(host, 'cloudsigma_profile_uuid', accounts[server['location']])
            for key, value in server.items():
                self.inventory.set_variable(host, f'cloudsigma_{key}', value)
            address = next((server[kind][0] for kind in preference if server[kind]), None)
            if address:
                self.inventory.set_variable(host, 'ansible_host', address)
            groups = [self._group('location', server['location'])]
            for tag in server['tags']:
                group = self._group('tag', tag)
                group_tags.setdefault(group, set()).add(tag)
                groups.append(group)
            for group in groups:
                self.inventory.add_group(group)
                self.inventory.add_child(group, host)
            hostvars = self.inventory.get_host(host).get_vars()
            self._set_composite_vars(self.get_option('compose'), hostvars, host, strict=strict)
            hostvars = self.inventory.get_host(host).get_vars()
            self._add_host_to_composed_groups(self.get_option('groups'), hostvars, host, strict=strict)
            self._add_host_to_keyed_groups(self.get_option('keyed_groups'), hostvars, host, strict=strict)
        for group, tags in group_tags.items():
            if len(tags) > 1:
                self.display.warning(f"tags {sorted(tags)} share the group '{group}'. Use the tags option for an exact match.")

    @staticmethod
    def _group(prefix, value):
        return f"{prefix}_{re.sub(r'[^A-Za-z0-9_]', '_', value)}"
