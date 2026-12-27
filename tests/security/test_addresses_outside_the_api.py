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

"""Whoever wants something from the server asks /api/v2. Any other address is on a short list with its reason. The routes come from the
running app, so a new one is checked without a change here. Those of plugins: tests/all_plugins. That every address of /api/v2 needs a
login is tested in tests/api/v2/test_security.py."""

API = '/api/v2/'
# Why an address is not below /api/v2. Nobody can manage anything there: an agent brings and takes its own files, a user logs in, and a
# browser gets the pages.
OUTSIDE = {
    '/beacon': 'agents call here', '/weather': 'agents that use the HTML contact call here', '/file/download': 'agents take their payloads',
    '/file/upload': 'agents bring their files', '/enter': 'the login form', '/logout': 'ends a login',
    '/': 'the web interface', '/{tail}': 'the web interface', '/gui': 'files of the web interface', '/assets': 'files of the web interface',
    '/api/docs': 'the manual of the API', '/api/docs/swagger.json': 'the manual of the API', '/static/swagger': 'files of that manual',
    '/{address}': 'the older API: one address reads, for plugins from before 5.4.0, the others say that they are gone',
}
MAY_BE_MISSING = {'/assets'}  # is there when the web interface is built
FEWEST = 55  # addresses of /api/v2, as many as on the day when this test was written


async def test_every_other_address_has_a_reason(api_v2_client):
    addresses = {route.resource.canonical for route in api_v2_client.app.router.routes() if route.resource}
    outside = {address for address in addresses if not address.startswith(API)}
    assert len(addresses) - len(outside) >= FEWEST
    assert outside - set(OUTSIDE) == set(), 'Put it below /api/v2, or give the reason why it cannot be there'
    assert set(OUTSIDE) - outside <= MAY_BE_MISSING, 'These need no line in OUTSIDE any more'
