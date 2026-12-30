"""Replaces the requests transport in test subprocesses. No request leaves the process."""
import base64
import io
import json
import os
from urllib.parse import parse_qs, urlsplit

if 'FAKE_CLOUDSIGMA_SCENARIO' in os.environ:
    import requests
    from requests.adapters import HTTPAdapter

    def send(self, request, **kwargs):
        with open(os.environ['FAKE_CLOUDSIGMA_SCENARIO']) as f:
            scenario = json.load(f)
        parts = urlsplit(request.url)
        with open(os.environ['FAKE_CLOUDSIGMA_LOG'], 'a') as f:
            f.write(f'{request.method} {parts.scheme}://{parts.netloc}{parts.path}\n')
        entry = scenario['routes'][parts.netloc + parts.path]
        login = base64.b64decode(request.headers['Authorization'].split()[1]).decode()
        if login not in scenario['logins']:
            status, body = 401, 'PRIVATE-RESPONSE-BODY'
        elif isinstance(entry, dict):
            status, body = entry['status'], entry['body']
        else:
            query = parse_qs(parts.query)
            limit, offset = int(query['limit'][0]), int(query['offset'][0])
            page = entry[offset:offset + min(limit, scenario['page_cap'])]
            status = 200
            body = json.dumps({'meta': {'limit': limit, 'offset': offset, 'total_count': len(entry)}, 'objects': page})
        response = requests.Response()
        response.status_code, response.url, response.request = status, request.url, request
        response.headers['Content-Type'] = 'application/json'
        response.raw = io.BytesIO(body.encode())
        return response

    HTTPAdapter.send = send
