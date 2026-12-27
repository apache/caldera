# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

"""The text of a request is UTF-8 or in one of a few other charsets that programs name. A request that names another one is told so.

The addresses come from the running server, the charsets from Python, so a new one is tested without a change here.
"""

import asyncio
import encodings
import json
import pkgutil
import re
import time
from encodings.aliases import aliases

import pytest
from aiohttp import hdrs, web

from app.api.v2.responses import CHARSETS, CODECS, apispec_request_validation_middleware
from app.utility.older_interface import ADDRESS
from tests.api.v2.changes_page import KEYS, NAME

JSON = 'application/json'
FORM = 'application/x-www-form-urlencoded'
CALLERS = {'nobody': {}, 'red': dict(KEY=KEYS['red'])}
IN_PYTHON = {module.name for module in pkgutil.iter_modules(encodings.__path__)} - {'aliases'} | set(aliases)
OTHERS = sorted(IN_PYTHON - CHARSETS) + ['unknown', 'utf.8', 'utf-8é', '-', 'x' * 4000]
ADDRESSES = [('POST', '/api/v2/abilities', JSON), ('PATCH', '/api/v2/config/main', JSON), ('POST', ADDRESS, JSON), ('POST', '/enter', FORM)]
LONG_NUMBER = b'-' + b'9' * 100000  # it is JSON, and a text in a form
SOON = 2  # seconds
BOUNDARY = 'boundary'


async def send(server, method, address, body, content_type, caller='red'):
    async with server.client.request(method, address, data=body, headers={hdrs.CONTENT_TYPE: content_type, **CALLERS[caller]},
                                     allow_redirects=False) as answer:
        return answer.status, await answer.read()


def is_refusal(answer):
    status, body = answer
    return status == 415 and set(json.loads(body)) == {'error', 'details'}


def form(*parts):
    """The body of a form, from the header lines and the content of each part."""
    lines = [b'\r\n'.join([b'--' + BOUNDARY.encode(), *(line.encode() for line in header), b'', content]) for header, content in parts]
    return b'\r\n'.join([*lines, b'--%s--' % BOUNDARY.encode(), b''])


def forms_that_name(charset):
    """A form can name a charset in three places."""
    text = 'Content-Disposition: form-data; name="username"'
    return {
        'text': form(([text, 'Content-Type: text/plain; charset=' + charset], LONG_NUMBER)),
        'name': form((["Content-Disposition: form-data; name*=%s''username" % charset], LONG_NUMBER)),
        'file name': form((["Content-Disposition: form-data; name=\"file\"; filename*=%s''a.txt" % charset], LONG_NUMBER))}


def test_the_charsets_are_found():
    assert set(CODECS) <= CHARSETS < IN_PYTHON and len(OTHERS) >= 250
    assert {'utf_8', 'utf8', 'us_ascii', 'iso_8859_1', 'windows_1252', 'utf_16'} <= CHARSETS


@pytest.mark.parametrize('caller', CALLERS)
@pytest.mark.parametrize('method, address, content_type', ADDRESSES)
async def test_another_charset_is_refused(method, address, content_type, caller, server):
    """Every caller gets the same answer."""
    wrong = {}
    for charset in OTHERS:
        start = time.monotonic()
        answer, (status, _) = await asyncio.gather(send(server, method, address, LONG_NUMBER, '%s; charset=%s' % (content_type, charset), caller),
                                                   send(server, 'GET', '/api/v2/health', None, JSON))
        if not is_refusal(answer) or status != 200 or time.monotonic() - start > SOON:
            wrong[charset] = answer[0], status
    assert wrong == {}


async def test_every_address_refuses_it(server):
    """Also one that takes no body, or bytes. What stands in the address does not matter then."""
    app = server.client.app
    routes = {(route.method, re.sub('{.*?}', NAME, route.resource.canonical)) for part in (app, *app._subapps) for route in part.router.routes() if route.resource}
    asked = sorted((method if method != '*' else 'POST', address) for method, address in routes if method not in ('HEAD', 'OPTIONS'))
    assert len(asked) >= 80
    for caller in CALLERS:
        assert [route for route in asked if not is_refusal(await send(server, *route, b'{}', JSON + '; charset=' + OTHERS[0], caller))] == []


@pytest.mark.parametrize('caller', CALLERS)
@pytest.mark.parametrize('address', ['/enter', '/api/v2/payloads', '/api/v2/abilities/upload'])
async def test_another_charset_within_a_form_is_refused(address, caller, server):
    wrong, others = {}, [charset for charset in OTHERS if re.fullmatch(r'[a-z0-9_]{1,31}', charset)]  # what can stand in each place
    assert len(others) >= 250
    for charset in others:
        for place, body in forms_that_name(charset).items():
            start = time.monotonic()
            answer = await send(server, 'POST', address, body, 'multipart/form-data; boundary=' + BOUNDARY, caller)
            if not is_refusal(answer) or time.monotonic() - start > SOON:
                wrong[charset, place] = answer[0]
    assert wrong == {}


@pytest.mark.parametrize('codec', CODECS)
async def test_the_accepted_charsets_are_read(codec, server):
    """By each of their names, as programs write them. ASCII has no other letters, but JSON can write them with it."""
    names = [name for name in CHARSETS if aliases.get(name, name) == codec]
    names += [change(name) for name in names for change in (str.upper, lambda name: name.replace('_', '-'), lambda name: '"%s"' % name)]
    assert len(names) >= 4
    for number, charset in enumerate(names):
        wanted = 'Überblick %d' % number
        body = json.dumps(dict(name=wanted, goals=[]), ensure_ascii=codec == 'ascii').encode(codec)
        status, answer = await send(server, 'POST', '/api/v2/objectives', body, '%s; charset=%s' % (JSON, charset))
        assert status == 200 and json.loads(answer)['name'] == wanted, charset


async def test_what_browsers_and_programs_send_is_read(server):
    """Most name no charset at all, and a request without a body has no text."""
    body = json.dumps(dict(name='Überblick', goals=[]), ensure_ascii=False).encode()
    for content_type in (JSON, JSON + ';charset=utf-8', JSON + '; charset=UTF-8', JSON + '; charset="utf-8"', JSON + '; charset='):
        status, answer = await send(server, 'POST', '/api/v2/objectives', body, content_type)
        assert status == 200 and json.loads(answer)['name'] == 'Überblick', content_type
    assert (await send(server, 'GET', '/api/v2/objectives', None, JSON + '; charset=unknown'))[0] == 200
    login = b'username=red&password=' + KEYS['red'].encode()
    parts = [([['Content-Disposition: form-data; name="%s"' % name, *lines] for name in ('username', 'password')]) for lines in ([], ['Content-Type: text/plain; charset=utf-8'])]
    for content, content_type in ((login, FORM), (login, FORM + '; charset=UTF-8'),
                                  *((form(*zip(headers, (b'red', KEYS['red'].encode()))), 'multipart/form-data; boundary=' + BOUNDARY) for headers in parts)):
        async with server.client.post('/enter', data=content, headers={hdrs.CONTENT_TYPE: content_type}, allow_redirects=False) as answer:
            assert answer.status == 302 and answer.cookies, content_type
            server.client.session.cookie_jar.clear()


async def test_names_of_files_with_other_letters_are_read(server):
    """As `filename`, and as `filename*`, which some libraries send."""
    for header in ('filename="Überblick.txt"', "filename*=utf-8''%C3%9Cberblick.txt", "filename*=UTF-8''%C3%9Cberblick.txt", 'filename="a;b*c.txt"'):
        body = form((['Content-Disposition: form-data; name="file"; ' + header], b'content'))
        status, answer = await send(server, 'POST', '/api/v2/payloads', body, 'multipart/form-data; boundary=' + BOUNDARY)
        assert status == 200, answer
    body = form((["Content-Disposition: form-data; name=\"file\"; filename*0=\"a\"; filename*1=\"b.txt\""], b'content'))
    assert is_refusal(await send(server, 'POST', '/api/v2/payloads', body, 'multipart/form-data; boundary=' + BOUNDARY))


@pytest.mark.parametrize('body', ['{"name": "\xe9 \\ud800"}', '{"name": "\xe9 %s"}', '{"name": "\xe9"'], ids=['half a pair', 'a text', 'no JSON'])
@pytest.mark.parametrize('charset', ['utf-8', 'latin-1', 'utf-16'])
async def test_an_error_is_about_the_request_in_every_charset(body, charset, aiohttp_client):
    """An error of the server itself stays one."""
    async def encode(request):
        json.loads(await request.text())
        return web.Response(body='\ud800'.encode())

    app = web.Application(middlewares=[apispec_request_validation_middleware])
    app.router.add_post('/encode', encode)
    client = await aiohttp_client(app)
    async with client.post('/encode', data=body.encode(charset), headers={hdrs.CONTENT_TYPE: '%s; charset=%s' % (JSON, charset)}) as answer:
        assert answer.status == (500 if '%s' in body else 400)


@pytest.mark.parametrize('end', [b'', b'\n'])
async def test_a_login_that_is_no_text(end, server):
    assert (await send(server, 'POST', '/enter', b'username=\xff&password=x' + end, FORM))[0] == 400
