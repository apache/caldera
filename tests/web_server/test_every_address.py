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

"""Every address of core that takes no parameter gives an answer, not an error of the server."""

import aiohttp_jinja2
import jinja2

# The pages that core shows, each from the plugin that brings it: the web interface, and the page that its html contact fills.
PAGES_OF_PLUGINS = {'index.html': 'magma', 'weather.html': 'stockpile'}


async def test_every_address_answers(api_v2_client):
    aiohttp_jinja2.get_env(api_v2_client.app).loader = jinja2.DictLoader(PAGES_OF_PLUGINS)
    addresses = {route.resource.canonical for route in api_v2_client.app.router.routes()
                 if route.method in ('GET', '*') and '{' not in route.resource.canonical} - {'/api/rest'}  # it has no GET
    assert len(addresses) >= 26, addresses
    failed = {}
    for address in sorted(addresses, key=lambda address: address == '/logout'):  # the login lasts until the end
        answer = await api_v2_client.get(address, headers=dict(KEY='ADMIN123'), allow_redirects=False)
        if answer.status >= 500:
            failed[address] = answer.status
    assert not failed
