# CloudSigma collection for Ansible

`cloudsigma.cloudsigma.servers` builds an Ansible inventory from the servers in one or more CloudSigma locations. It only reads from the API.

## Install

You need ansible-core 2.20 or later and the CloudSigma Python SDK in the same Python environment. The collection is not on Ansible Galaxy yet, so build it from a checkout:

```sh
python -m pip install 'cloudsigma>=3.1.3'
python ci/build_collection.py dist
ansible-galaxy collection install --offline dist/cloudsigma-cloudsigma-1.0.0.tar.gz
```

The build helper stages only `galaxy.yml`, `LICENSE`, `README.md`,
`meta/runtime.yml`, `plugins/inventory/servers.py`, and `plugins/modules/tag.py`
before invoking `ansible-galaxy`. It refuses existing output directories and
missing or symlinked inputs, and checks the archive contents, source bytes and
manifest checksums.
Use a fresh output directory for each build.

## Use

Create a file whose name ends in `cloudsigma.yml`, for example `production.cloudsigma.yml`:

```yaml
plugin: cloudsigma.cloudsigma.servers
locations:
  - zrh
tags:
  - web
```

Set `CLOUDSIGMA_USERNAME` and `CLOUDSIGMA_PASSWORD` in the environment, then check the result:

```sh
export ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED=true
ansible-inventory -i production.cloudsigma.yml --graph
```

Without that setting, Ansible only warns when an inventory fails and carries on without its hosts.

Run `ansible-doc -t inventory cloudsigma.cloudsigma.servers` for every option.

## Managing tags

The `cloudsigma.cloudsigma.tag` module can create a tag, delete a tag, or rename an existing tag. It requires a pinned `profile_uuid` for the authenticated login profile, and accepts only built-in location codes (never an arbitrary endpoint). Credentials are module parameters marked `no_log`; store them with Ansible Vault. When selecting by name, more than one match is an error; use `uuid` to disambiguate. Ansible playbook `--check` reports intended changes without applying them.

```yaml
- name: Ensure web tag exists
  cloudsigma.cloudsigma.tag:
    location: zrh
    username: "{{ cloudsigma_username }}"
    password: "{{ cloudsigma_password }}"
    profile_uuid: "{{ cloudsigma_profile_uuid }}"
    name: web
    state: present
  no_log: true
```

To rename, specify `uuid` and `new_name` (rename by name is rejected because it is not convergent on a second run). To remove, specify `uuid` or an unambiguous `name` and `state: absent`. The returned `tag` contains only UUID and name; API bodies and secret fields are not returned.

## What you get

- Hosts are named `<location>_<server UUID>`, so renamed servers and duplicate names are safe. The display name is in `cloudsigma_name`.
- Groups are `location_<code>` and `tag_<name>`. Characters that are not valid in a group name become underscores. `keyed_groups`, `groups` and `compose` also work.
- `ansible_host` is the first public IPv4 address, then public IPv6. Change `address_preference` to use private addresses. A server without a matching address is still listed, but has no `ansible_host`.
- Only running servers are included by default. Change `statuses` to include others.
- If any location cannot be read completely, no hosts are added.
- To require at least one matching host, set `require_hosts: true` and use `ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED=true`. Otherwise an empty result is valid.

## Combining accounts

Use a separate trusted inventory file and credentials for each account. Pin the expected **login profile UUID** at every location in each file, for example:

```yaml
plugin: cloudsigma.cloudsigma.servers
locations: [zrh]
account_uuids:
  zrh: 00000000-0000-4000-8000-000000000001  # replace with the profile UUID
```

With `account_uuids`, hosts are named `<location>_<profile UUID>_<server UUID>`. The plugin verifies the profile before reading servers or using cached inventory. `cloudsigma_profile_uuid` identifies the signed-in account, while `cloudsigma_account_uuid` is the owner reported by the server and can differ on shared resources. Without this option, single-account host names stay unchanged. A source that would overwrite an existing alias is refused before adding its hosts.

## Credentials and private data

- The same username and password are sent to every location you list. Some locations are run by partners on their own domains, so only list locations where you use that account.
- VNC passwords and cloud-init user data never reach the inventory or its cache. Other server metadata is only included if you name the key in `metadata_keys`.
- Caching is off by default. Use a private cache directory and a positive `cache_timeout` in seconds (Ansible default: 3600). Cache entries are separated by inventory file, username, endpoints, selected metadata keys and profile pins. Without profile pins, cache hits do not reauthenticate. Flush the cache after access changes.

## Older script

The standalone `ansiblecs.py` script is still in the repository. See [its documentation](https://github.com/cloudsigma/ansible-cloudsigma/blob/master/INSTALL.md).
