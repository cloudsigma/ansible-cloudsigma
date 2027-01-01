#!/usr/bin/env python3
"""Stage the inventory collection from explicit inputs, then verify before copying."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ('LICENSE', 'README.md', 'meta/runtime.yml', 'plugins/inventory/servers.py',
           'plugins/modules/tag.py')
DIRS = {'meta', 'plugins', 'plugins/inventory', 'plugins/modules'}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_input(name):
    path = ROOT
    for part in Path(name).parts:
        path = path / part
        require(not path.is_symlink(), f'refusing symlink input: {name}')
    require(path.is_file(), f'missing required input: {name}')
    return path.read_bytes()


def verify(archive, inputs):
    files = set(SOURCES) | {'FILES.json', 'MANIFEST.json'}
    require(archive.is_file() and not archive.is_symlink(), 'invalid archive file')
    with tarfile.open(archive, 'r:gz') as package:
        members = package.getmembers()
        names = [member.name for member in members]
        require(len(names) == len(set(names)) and set(names) == files | DIRS, 'wrong archive members')
        for member in members:
            require(member.isdir() if member.name in DIRS else member.isfile(), 'wrong archive member type')
        data = {name: package.extractfile(name).read() for name in files}
    manifest = json.loads(data['MANIFEST.json'])
    info = manifest['collection_info']
    require((info['namespace'], info['name']) == ('cloudsigma', 'cloudsigma'), 'wrong collection identity')
    require(archive.name == f"cloudsigma-cloudsigma-{info['version']}.tar.gz", 'wrong archive name')
    meta = manifest['file_manifest_file']
    require(meta['name'] == 'FILES.json' and meta['chksum_type'] == 'sha256'
            and meta['chksum_sha256'] == digest(data['FILES.json']), 'wrong file manifest digest')
    records = json.loads(data['FILES.json'])['files']
    index = {item['name']: item for item in records}
    require(len(records) == len(index) and set(index) == set(SOURCES) | DIRS | {'.'}, 'wrong file index')
    require(all(index[name]['ftype'] == 'dir' for name in DIRS | {'.'}), 'wrong directory type')
    for name in SOURCES:
        entry = index[name]
        require(entry['ftype'] == 'file' and data[name] == inputs[name] and entry['chksum_type'] == 'sha256'
                and entry['chksum_sha256'] == digest(inputs[name]), f'wrong collection content: {name}')


def main():
    require(len(sys.argv) == 2, 'usage: python ci/build_collection.py NEW_OUTPUT_DIRECTORY')
    output = Path(sys.argv[1]).absolute()
    require(not output.exists() and not output.is_symlink(), f'refusing existing output: {output}')
    require(output.parent.is_dir(), 'output parent must exist')
    galaxy = shutil.which('ansible-galaxy')
    require(galaxy, 'ansible-galaxy not found on PATH')
    inputs = {name: read_input(name) for name in ('galaxy.yml', *SOURCES)}
    with tempfile.TemporaryDirectory(prefix='cloudsigma-collection-') as temp:
        stage = Path(temp) / 'src'
        built = Path(temp) / 'built'
        built.mkdir()
        for name, data in inputs.items():
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        env = {'PATH': os.defpath, 'HOME': temp, 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
        subprocess.run([str(Path(galaxy).absolute()), 'collection', 'build', str(stage), '--output-path', str(built)],
                       check=True, cwd=temp, env=env)
        archives = list(built.glob('*.tar.gz'))
        require(len(archives) == 1, 'expected exactly one collection archive')
        archive = archives[0]
        verify(archive, inputs)
        output.mkdir(mode=0o700)
        destination = output / archive.name
        with archive.open('rb') as source, destination.open('xb') as target:
            shutil.copyfileobj(source, target)
        require(digest(destination.read_bytes()) == digest(archive.read_bytes()), 'output digest mismatch')
        print(f'Built {destination} ({digest(destination.read_bytes())})')


if __name__ == '__main__':
    main()
