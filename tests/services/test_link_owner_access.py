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

# Tests for link authorization by owner (RestService._get_authorized_link via display_result and
# update_chain_data): a link is owned by the operation(s) holding it, else by the agent(s) holding it.
import uuid

import pytest
from aiohttp import web
from unittest.mock import AsyncMock, MagicMock

from tests.services.test_rest_svc import setup_rest_svc_test  # noqa: F401  (reuse fixture)

from app.objects.secondclass.c_link import Link as _Link

_STATES = _Link.states.fget(None)   # Link.states is a property returning a constant dict
START = _STATES['EXECUTE']           # a real state, distinct from the one requested
REQUESTED = _STATES['DISCARD']


@pytest.mark.usefixtures("setup_rest_svc_test")
class TestLinkOwnerAccess:

    def _svc(self, event_loop, rest_svc, data_svc, app_svc, file_svc):
        """Takes the fixtures -> a RestService wired to the given services (event_svc stubbed, since
        updating a link's status fires an event). No side effects beyond service registration."""
        svc = rest_svc(event_loop)
        for name, s in (('app_svc', app_svc), ('data_svc', data_svc), ('file_svc', file_svc),
                        ('event_svc', MagicMock(fire_event=AsyncMock()))):
            svc.add_service(name, s)
        return svc

    def _link(self, event_loop, data_svc, link, paw):
        """Takes the link fixture and a paw -> a new Link with a unique id and status START."""
        ability = event_loop.run_until_complete(data_svc.locate('abilities', match=dict(ability_id='456')))[0]
        lnk = link(command='', paw=paw, ability=ability, executor=list(ability.executors)[0],
                   id='lnk-' + uuid.uuid4().hex[:10])
        lnk.status = START
        return lnk

    def _agent_with(self, event_loop, data_svc, agent, lnk, group):
        """Stores a NEW agent (unique paw) of `group` holding lnk; returns the agent."""
        a = agent(sleep_min=1, sleep_max=2, watchdog=0, paw='paw-' + uuid.uuid4().hex[:8], group=group)
        a.links.append(lnk)
        event_loop.run_until_complete(data_svc.store(a))
        return a

    def _op_with(self, event_loop, data_svc, operation, adversary, lnk, access):
        """Stores a NEW running operation (unique id) with `access` whose chain holds lnk."""
        op = operation(name='op-' + uuid.uuid4().hex[:8], agents=[], adversary=adversary(),
                       id='op-' + uuid.uuid4().hex[:8], access=access, state='running')
        op.add_link(lnk)
        event_loop.run_until_complete(data_svc.store(op))
        return op

    def _acc(self, svc, *groups):
        """Takes group names ('RED', 'BLUE') -> an access dict with those groups plus APP."""
        return dict(access=tuple(getattr(svc.Access, g) for g in groups) + (svc.Access.APP,))

    def _read(self, event_loop, svc, lnk, access):
        """Reads lnk's result as `access` -> display_result's dict; raises its HTTP errors."""
        return event_loop.run_until_complete(svc.display_result({'link_id': lnk.id}, access=access))

    def _update(self, event_loop, svc, lnk, access):
        """Requests status REQUESTED on lnk as `access` via update_chain_data; raises its HTTP errors."""
        return event_loop.run_until_complete(svc.update_chain_data({'link_id': lnk.id, 'status': REQUESTED}, access=access))

    # ---- agent-held links (direct tasking) ------------------------------------------------------------

    def test_agent_link_same_group_reads_and_updates(self, event_loop, rest_svc, data_svc, app_svc, file_svc, agent, link):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        lnk = self._link(event_loop, data_svc, link, 'x')
        self._agent_with(event_loop, data_svc, agent, lnk, 'red')
        assert self._read(event_loop, svc, lnk, self._acc(svc, 'RED'))['link']['id'] == lnk.id
        assert self._read(event_loop, svc, lnk, self._acc(svc, 'RED', 'BLUE'))['link']['id'] == lnk.id
        self._update(event_loop, svc, lnk, self._acc(svc, 'RED'))
        assert lnk.status == REQUESTED

    def test_agent_link_other_group_denied(self, event_loop, rest_svc, data_svc, app_svc, file_svc, agent, link):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        lnk = self._link(event_loop, data_svc, link, 'x')
        self._agent_with(event_loop, data_svc, agent, lnk, 'red')
        with pytest.raises(web.HTTPForbidden):
            self._read(event_loop, svc, lnk, self._acc(svc, 'BLUE'))
        with pytest.raises(web.HTTPForbidden):
            self._update(event_loop, svc, lnk, self._acc(svc, 'BLUE'))
        assert lnk.status == START

    # ---- operation-held links ---------------------------------------------------------------------------

    def test_operation_link_update_allowed_and_denied(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                      link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        lnk = self._link(event_loop, data_svc, link, 'x')
        self._op_with(event_loop, data_svc, operation, adversary, lnk, svc.Access.BLUE)
        with pytest.raises(web.HTTPForbidden):
            self._update(event_loop, svc, lnk, self._acc(svc, 'RED'))
        assert lnk.status == START
        self._update(event_loop, svc, lnk, self._acc(svc, 'BLUE'))
        assert lnk.status == REQUESTED

    def test_operation_takes_precedence_over_agent(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                   agent, link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        lnk = self._link(event_loop, data_svc, link, 'x')
        self._agent_with(event_loop, data_svc, agent, lnk, 'red')
        self._op_with(event_loop, data_svc, operation, adversary, lnk, svc.Access.BLUE)
        with pytest.raises(web.HTTPForbidden):
            self._read(event_loop, svc, lnk, self._acc(svc, 'RED'))
        with pytest.raises(web.HTTPForbidden):
            self._update(event_loop, svc, lnk, self._acc(svc, 'RED'))
        assert lnk.status == START
        assert self._read(event_loop, svc, lnk, self._acc(svc, 'BLUE'))['link']['id'] == lnk.id

    def test_all_owning_operations_must_match(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                              link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        lnk = self._link(event_loop, data_svc, link, 'x')
        self._op_with(event_loop, data_svc, operation, adversary, lnk, svc.Access.RED)
        self._op_with(event_loop, data_svc, operation, adversary, lnk, svc.Access.BLUE)
        for group in ('RED', 'BLUE'):
            with pytest.raises(web.HTTPForbidden):
                self._read(event_loop, svc, lnk, self._acc(svc, group))
        assert self._read(event_loop, svc, lnk, self._acc(svc, 'RED', 'BLUE'))['link']['id'] == lnk.id

    # ---- input edges -----------------------------------------------------------------------------------

    def test_empty_access_denied(self, event_loop, rest_svc, data_svc, app_svc, file_svc, agent, link):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        lnk = self._link(event_loop, data_svc, link, 'x')
        self._agent_with(event_loop, data_svc, agent, lnk, 'red')
        for access in (dict(access=()), {}):
            with pytest.raises(web.HTTPForbidden):
                self._read(event_loop, svc, lnk, access)
            with pytest.raises(web.HTTPForbidden):
                self._update(event_loop, svc, lnk, access)
        assert lnk.status == START

    def test_missing_link_404(self, event_loop, rest_svc, data_svc, app_svc, file_svc):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        red = self._acc(svc, 'RED')
        with pytest.raises(web.HTTPNotFound):
            event_loop.run_until_complete(svc.display_result({'link_id': 'no-such-link'}, access=red))
        with pytest.raises(web.HTTPNotFound):
            event_loop.run_until_complete(svc.update_chain_data({'link_id': 'no-such-link', 'status': 1}, access=red))

    def test_duplicate_id_across_operations_fails_closed(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                         link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        a = self._link(event_loop, data_svc, link, 'x')
        b = self._link(event_loop, data_svc, link, 'y')
        b.id = a.id                                   # two objects, one id, in red and blue operations
        self._op_with(event_loop, data_svc, operation, adversary, a, svc.Access.RED)
        self._op_with(event_loop, data_svc, operation, adversary, b, svc.Access.BLUE)
        for group in ('RED', 'BLUE'):
            with pytest.raises(web.HTTPForbidden):
                self._read(event_loop, svc, a, self._acc(svc, group))

    def test_potential_only_link_is_404(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                        link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        lnk = self._link(event_loop, data_svc, link, 'x')
        op = operation(name='op-' + uuid.uuid4().hex[:8], agents=[], adversary=adversary(),
                       id='op-' + uuid.uuid4().hex[:8], access=svc.Access.RED, state='running')
        op.potential_links.append(lnk)
        event_loop.run_until_complete(data_svc.store(op))
        with pytest.raises(web.HTTPNotFound):
            self._read(event_loop, svc, lnk, self._acc(svc, 'RED'))

    def test_duplicate_id_operation_vs_agent_fails_closed(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                          agent, link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        a = self._link(event_loop, data_svc, link, 'x')
        b = self._link(event_loop, data_svc, link, 'y')
        b.id = a.id                                   # distinct objects, one id: blue operation vs red agent
        self._op_with(event_loop, data_svc, operation, adversary, a, svc.Access.BLUE)
        self._agent_with(event_loop, data_svc, agent, b, 'red')
        for group in ('RED', 'BLUE'):
            with pytest.raises(web.HTTPForbidden):
                self._read(event_loop, svc, a, self._acc(svc, group))

    def test_int_and_str_ids_are_one_owner_key(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                               link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        a = self._link(event_loop, data_svc, link, 'x')
        b = self._link(event_loop, data_svc, link, 'y')
        a.id, b.id = '654321', 654321                 # same id as str and int, in red and blue operations
        self._op_with(event_loop, data_svc, operation, adversary, a, svc.Access.RED)
        self._op_with(event_loop, data_svc, operation, adversary, b, svc.Access.BLUE)
        for group in ('RED', 'BLUE'):
            with pytest.raises(web.HTTPForbidden):
                self._read(event_loop, svc, a, self._acc(svc, group))
