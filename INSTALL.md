# Standalone inventory script

This page covers the older `ansiblecs.py` script. For new work, use the [inventory plugin](README.md).

`ansiblecs.py` reads running servers and tags from CloudSigma NEXT and prints Ansible-compatible JSON. This is a standalone script, not an Ansible collection. **It connects only to `https://next.cloudsigma.com/api/2.0/`.** It ignores the SDK's location and credential configuration. Do not supply credentials for other locations.

## Quick start

Follow [Installation](#installation) to install the pinned SDK in a private virtual environment. Each invocation authenticates against the NEXT profile, including cache reads. Supply exactly one JSON object with nonempty `username` (account email) and `password` strings on standard input. Use a protected secret-manager pipe or a private file outside the repository, readable only by your account. Never put credentials in arguments, environment variables or shell history. Keep inventory output private.

From the repository root, replace the path with your existing private JSON file. Run the steps in order and stop on any error:

```sh
CREDENTIALS_FILE=/path/to/protected/credentials.json
.venv/bin/python ./ansiblecs.py --refreshdb < "$CREDENTIALS_FILE" &&
.venv/bin/python ./ansiblecs.py --list < "$CREDENTIALS_FILE" &&
.venv/bin/python ./ansiblecs.py --host example-server < "$CREDENTIALS_FILE"
```

`--refreshdb` prints `{}` on success. `--list` returns hosts, tag groups and `_meta.hostvars`. `--host NAME` returns variables for one host or `{}` when absent. Replace `example-server` with a running server name.

## Why not just use `ansible -i ansiblecs.py`?

Ansible’s [script inventory plugin](https://docs.ansible.com/projects/ansible/latest/collections/ansible/builtin/script_inventory.html) can invoke `--list`, but it does not provide this script’s JSON credentials or perform its `--refreshdb` step. Direct use as a default inventory is not a complete setup.

## Limits and failure behaviour

- The private cache in `~/.cache-cloudsigma-inventory` is scoped to the endpoint and profile UUID. It expires after 300 seconds. Reads never refresh it. Use a user-owned directory (0700) with no symlink or group/world-writable ancestors. The legacy shared pickle cache is not used.
- Refresh requests the profile, server details and tags. Each list must fit one page of at most 100 objects. Each response and the cached document are limited to 256 KiB; credential input is limited to 8192 bytes.
- Every running server must have a unique name and UUID and IPv4 on its first NIC. Tag names must be unique and must not collide with host names. Reserved names, missing addresses, IPv6-only hosts or incomplete pages can block the entire refresh. A failed refresh can leave an older cache in place: do not treat it as new inventory.
- The script uses read-only API requests. The [CI workflow](.github/workflows/offline.yml) checks synthetic cases with the pinned SDK, not a live deployment or a supported Ansible controller matrix.

## Installation

`ansiblecs.py` is a standalone executable and is not part of the Ansible collection. Its SDK dependency is the immutable `pycloudsigma` source archive pinned in `requirements.txt` (commit `e59a412db46ae5de466e78d622140b0fd6bf93c3`, archive SHA-256 recorded there). The source metadata says `cloudsigma 3.0.0rc1`; that is not a claim of a matching PyPI release. The separately published [SDK 3.1.3](https://pypi.org/project/cloudsigma/3.1.3/) is not the version pinned or tested by this workflow.

Supported by the current offline CI matrix: Python 3.10, 3.11, and 3.12. From the repository root, substitute one of these Python interpreters:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip --isolated install --index-url https://pypi.org/simple --require-hashes -r ci/requirements-3.12.lock
.venv/bin/python -m pip --isolated install --no-deps --no-build-isolation -r requirements.txt
.venv/bin/python -m pip check
```

For Python 3.10 or 3.11, use the corresponding `ci/requirements-3.10.lock` or `ci/requirements-3.11.lock` file. Keep the virtual environment private and do not install globally. The first install gets the hash-pinned build/runtime dependencies; the second fetches the immutable source archive, verifies its hash, and builds/installs using the locked tools.

CI checks out the same full SDK source commit, installs the matching hash-locked dependency set, builds a wheel without isolation, installs it without index access, and verifies every installed SDK Python file against the source checkout before running the finite offline tests. CI runs on Python 3.10–3.12; no broader runtime support is implied.

### Invocation

Use the [quick start](#quick-start) from the repository root. Both the explicit cache refresh and subsequent inventory reads require protected JSON on stdin. The script is restricted to NEXT and does not use the normal SDK configuration file.

### Offline verification

Run the identity-checked suite with the exact SDK checkout at `sdk-source/` as in [CI](.github/workflows/offline.yml). This test requires the pinned SDK to be installed in the virtual environment and a private home directory without group/world-writable ancestors. It checks recovery from failed refreshes as well as normal inventory reads.

```sh
.venv/bin/python -I -B ci/run_offline.py
```

Keep offline installation artifacts separate from the checkout. Retain the verified dependency wheels and record the locally built SDK wheel’s digest before offline use; wheel bytes can vary with build timestamps. The pinned source hash identifies the input, not every possible built wheel.
