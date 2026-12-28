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

"""Each contact with an address on the web server answers a beacon that it cannot read, and the log has at most one line for it.

The contacts and their addresses are found at run time, so a new one is tested without a change here."""

import json
import logging
from base64 import b64encode
from importlib import import_module
from types import SimpleNamespace

import aiohttp_jinja2
import jinja2
import pytest
from aiohttp import web

from app.service.contact_svc import ContactService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.contacts.contact_settings import CONTACTS, LocalSettings

MAX_SIZE = 1024  # bytes of a request that the server of this test takes
UNREADABLE = dict(empty=b'', no_base64=b'!', no_json=b64encode(b'no JSON'), no_profile=b64encode(b'[]'), no_text_as_paw=b64encode(b'{"paw": ["a"]}'),
                  too_long=b64encode(json.dumps(dict(paw='a' * MAX_SIZE)).encode()))


class _Addresses:
    """Stands in for the router: notes the routes that a contact adds."""

    def __init__(self):
        """Start with no route."""
        self.routes = []

    def add_route(self, method, path, handler):
        """Note one route: its method ('*' for any), its path and the function that answers."""
        self.routes.append((method, path, handler))


async def _contacts_on_the_web_server(monkeypatch):
    """Start those contacts that name the web server in their code -> {name of the module: its routes}."""
    monkeypatch.setattr(BaseWorld, '_app_configuration', dict(main=LocalSettings(), agents={}))
    monkeypatch.setattr(BaseService, '_services', {})
    found = {}
    for name in CONTACTS:
        module, router = import_module('app.contacts.%s' % name), _Addresses()
        if 'application' in module.Contact.start.__code__.co_names:
            services = dict(app_svc=SimpleNamespace(application=SimpleNamespace(router=router)), contact_svc=ContactService())
            await module.Contact(services).start()
            found[name] = router.routes
    return found


async def test_the_contacts_are_found(monkeypatch):
    found = await _contacts_on_the_web_server(monkeypatch)
    assert {'contact_http', 'contact_html'} <= found.keys() and all(found.values())


@pytest.mark.parametrize('kind', UNREADABLE)
async def test_an_unreadable_beacon_is_answered(monkeypatch, caplog, aiohttp_client, kind):
    for name, routes in (await _contacts_on_the_web_server(monkeypatch)).items():
        application = web.Application(client_max_size=MAX_SIZE)
        aiohttp_jinja2.setup(application, loader=jinja2.FunctionLoader(lambda template: 'a page'))
        for route in routes:
            application.router.add_route(*route)
        client = await aiohttp_client(application)
        for method, path, _ in routes:
            caplog.clear()
            async with client.request('POST' if method == '*' else method, path, data=UNREADABLE[kind]) as answer:
                text = await answer.text()
            lines = [record for record in caplog.records if record.levelno >= logging.WARNING]
            assert answer.status < 500, (name, path)
            assert len(lines) <= 1 and not any(record.exc_info for record in lines), (name, path)
            if name == 'contact_http':
                assert (answer.status, text, len(lines)) == (400, '', 1)
