# Copyright: CloudSigma
# GNU General Public License v3.0 (see LICENSE or https://www.gnu.org/licenses/gpl-3.0.txt)
from __future__ import annotations

DOCUMENTATION = r'''
---
module: tag
short_description: Manage one CloudSigma tag
version_added: 1.0.0
description:
  - Creates, removes, or renames one tag using the CloudSigma SDK.
  - A name selector must resolve to exactly one tag; use UUID when names collide.
options:
  location:
    description: CloudSigma location code from the collection's pinned endpoint map.
    type: str
    required: true
  username:
    description: CloudSigma account email.
    type: str
    required: true
  password:
    description: CloudSigma account password.
    type: str
    required: true
  profile_uuid:
    description: Expected UUID of the authenticated CloudSigma login profile.
    type: str
    required: true
  state:
    description: Whether the selected tag should exist.
    type: str
    choices: [present, absent]
    default: present
  name:
    description: Exact tag name to create or select. If UUID is also supplied, the name must match.
    type: str
  uuid:
    description: Existing tag UUID. Required for rename.
    type: str
  new_name:
    description: New name when renaming a tag selected by UUID.
    type: str
requirements:
  - cloudsigma >= 3.1.3
author: CloudSigma (@cloudsigma)
'''

EXAMPLES = r'''
- cloudsigma.cloudsigma.tag:
    location: zrh
    username: '{{ cloudsigma_username }}'
    password: '{{ cloudsigma_password }}'
    profile_uuid: 00000000-0000-4000-8000-000000000001
    name: web
    state: present
  no_log: true
'''

RETURN = r'''
tag:
  description: Sanitized tag identity; no API body or credentials are returned.
  returned: when a tag is found or changed
  type: dict
  sample: {uuid: "00000000-0000-4000-8000-000000000001", name: web}
'''

from ansible.module_utils.basic import AnsibleModule

# Match the collection inventory plugin's pinned built-in location endpoints.
ENDPOINTS = {
    'cai': 'https://cai.cloudadore.com/api/2.0/', 'crk': 'https://crk.cloudsigma.com/api/2.0/',
    'dub': 'https://ec.servecentric.com/api/2.0/', 'dus': 'https://dus.cloudsigma.com/api/2.0/',
    'fra': 'https://fra.cloudsigma.com/api/2.0/', 'gbe': 'https://cloud.mascom.bw/api/2.0/',
    'gbe2': 'https://clouddr.mascom.bw/api/2.0/', 'gva': 'https://gva.cloudsigma.com/api/2.0/',
    'jhb': 'https://jhb.cloudsigma.com/api/2.0/', 'mnl': 'https://mnl.cloudsigma.com/api/2.0/',
    'mnl2': 'https://mnl2.cloudsigma.com/api/2.0/', 'mty': 'https://mty.stratospherecloud.com/api/2.0/',
    'per': 'https://per.cloudsigma.com/api/2.0/', 'pom': 'https://kumulcloud.com.pg/api/2.0/',
    'ruh': 'https://ruh.cld.v2.sa/api/2.0/', 'tyo': 'https://tyo.cloudsigma.com/api/2.0/',
    'wdc': 'https://wdc.alpha3cloud.com/api/2.0/', 'zrh': 'https://zrh.cloudsigma.com/api/2.0/',
}


def _all_tags(api):
    # SDK's iter_items follows bounded offset pages and validates envelope/progress.
    rows = [_identity(item) for item in api.iter_items(limit=100, max_pages=1000)]
    if len({item['uuid'] for item in rows}) != len(rows):
        raise ValueError('Duplicate tag identity')
    return rows


def _canonical_uuid(value):
    import uuid
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value.lower()
    except (ValueError, TypeError, AttributeError):
        return False


def _identity(item):
    if not isinstance(item, dict) or not _canonical_uuid(item.get('uuid')) or not isinstance(item.get('name'), str):
        raise ValueError('CloudSigma returned a malformed tag')
    return {'uuid': item['uuid'].lower(), 'name': item['name']}


def run_module():
    module = AnsibleModule(
        argument_spec={
            'location': {'type': 'str', 'required': True},
            'username': {'type': 'str', 'required': True, 'no_log': True},
            'password': {'type': 'str', 'required': True, 'no_log': True},
            'profile_uuid': {'type': 'str', 'required': True},
            'state': {'type': 'str', 'choices': ['present', 'absent'], 'default': 'present'},
            'name': {'type': 'str'},
            'uuid': {'type': 'str'},
            'new_name': {'type': 'str'},
        },
        supports_check_mode=True,
    )
    p = module.params
    location, name, tag_uuid, new_name = p['location'], p['name'], p['uuid'], p['new_name']
    if location not in ENDPOINTS:
        module.fail_json(msg='unsupported CloudSigma location; no arbitrary endpoint is accepted')
    if name is not None and not name.strip():
        module.fail_json(msg='name must not be empty')
    if new_name is not None and not new_name.strip():
        module.fail_json(msg='new_name must not be empty')
    if p['state'] == 'absent' and not (tag_uuid or name):
        module.fail_json(msg='state=absent requires uuid or name')
    if p['state'] == 'present' and not name and not (tag_uuid and new_name):
        module.fail_json(msg='state=present requires name, or uuid with new_name')
    if new_name and not tag_uuid:
        module.fail_json(msg='new_name requires uuid; rename by name is not convergent')
    if p['state'] == 'absent' and new_name:
        module.fail_json(msg='new_name cannot be used with absent')
    for field, value in (('profile_uuid', p['profile_uuid']), ('uuid', tag_uuid)):
        if value is not None and not _canonical_uuid(value):
            module.fail_json(msg=f'{field} must be a canonical UUID')
    tag_uuid = tag_uuid.lower() if tag_uuid else None
    try:
        from cloudsigma.resource import Profile, Tags
        endpoint = ENDPOINTS[location]
        profile = Profile(api_endpoint=endpoint, username=p['username'], password=p['password'], login_method='basic', timeout=30).get()
        if not isinstance(profile, dict) or profile.get('uuid') != p['profile_uuid'].lower():
            return module.fail_json(msg='authenticated profile UUID does not match profile_uuid')
        api = Tags(api_endpoint=endpoint, username=p['username'], password=p['password'], login_method='basic', timeout=30)
        matches = _all_tags(api)
        if tag_uuid:
            matches = [t for t in matches if t.get('uuid') == tag_uuid]
        elif name:
            matches = [t for t in matches if t.get('name') == name]
        if len(matches) > 1:
            return module.fail_json(msg='tag selector is ambiguous; select by UUID')
        selected = _identity(matches[0]) if matches else None
        if selected and name and selected['name'] != name:
            module.fail_json(msg='supplied name does not match the selected UUID')
        if p['state'] == 'absent':
            if selected is None:
                module.exit_json(changed=False, tag=None)
            if not module.check_mode:
                api.delete(selected['uuid'])
                remaining = [item for item in _all_tags(api) if item.get('uuid') == selected['uuid']]
                if remaining:
                    module.fail_json(msg='tag deletion readback still found the tag')
            module.exit_json(changed=True, tag=selected)
        if selected is None:
            if tag_uuid:
                module.fail_json(msg='cannot create a tag using only uuid; provide name')
            if module.check_mode:
                module.exit_json(changed=True, tag={'uuid': None, 'name': name})
            created = _identity(api.create({'name': name}))
            if created['name'] != name or not _canonical_uuid(created['uuid']):
                module.fail_json(msg='tag create response identity did not match requested name')
            observed = [item for item in _all_tags(api) if item.get('uuid') == created['uuid']]
            if len(observed) != 1 or _identity(observed[0]) != created:
                module.fail_json(msg='tag create readback did not match response')
            module.exit_json(changed=True, tag=created)
        if new_name:
            if selected['name'] == new_name:
                module.exit_json(changed=False, tag=selected)
            if module.check_mode:
                module.exit_json(changed=True, tag={'uuid': selected['uuid'], 'name': new_name})
            api.update(selected['uuid'], {'name': new_name})
            observed = [item for item in _all_tags(api) if item.get('uuid') == selected['uuid']]
            if len(observed) != 1 or _identity(observed[0]) != {'uuid': selected['uuid'], 'name': new_name}:
                module.fail_json(msg='tag update readback did not match requested identity')
            module.exit_json(changed=True, tag=_identity(observed[0]))
        module.exit_json(changed=False, tag=selected)
    except (SystemExit,):
        raise
    except Exception:
        # Do not leak SDK exception text, which may include request details.
        module.fail_json(msg='CloudSigma tag operation failed; API details were redacted')


def main():
    run_module()


if __name__ == '__main__':
    main()
