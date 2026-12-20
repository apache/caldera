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

# Tests for access scoping of (1) applying a potential link (RestService.apply_potential_link: the link's paw must
# name an existing agent that matches the caller) and (2) the agents an operation holds (an operation owned by a
# team, RED or BLUE, holds only that team's agents: legacy create and schedule, v2 setup, refresh, scheduled runs)
# and (3) listing potential links for a paw (RestService.get_potential_links: the paw must match the caller).
# The trusted in-process paths (access=None; HIDDEN or APP operations) keep their behaviour.
import asyncio
import uuid
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web

from tests.services.test_app_svc import _StopScheduler, _build_app_svc_before_loop
from tests.services.test_rest_svc import setup_rest_svc_test  # noqa: F401  (reuse fixture)

from app.api.v2.handlers.schedule_api import ScheduleApi
from app.api.v2.managers.operation_api_manager import OperationApiManager
from app.objects.c_ability import Ability
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link as _Link

_STATES = _Link.states.fget(None)   # Link.states is a property returning a constant dict
EXECUTE = _STATES['EXECUTE']
_NOT_LOADABLE = ('collect', 'finish', 'decide', 'pid', 'output', 'unique', 'agent_reported_time', 'host')


def _uid(prefix):
    return '%s-%s' % (prefix, uuid.uuid4().hex[:8])


def _acc(svc, *groups):
    """Takes group names ('RED', 'BLUE') -> an access dict with those groups plus APP (as rest_api builds it)."""
    return dict(access=tuple(getattr(svc.Access, g) for g in groups) + (svc.Access.APP,))


def _store_agent(event_loop, data_svc, agent, group):
    """Stores a NEW agent (unique paw) of `group`; its access follows the group at creation (blue -> BLUE)."""
    a = agent(sleep_min=1, sleep_max=2, watchdog=0, paw=_uid('paw'), group=group)
    event_loop.run_until_complete(data_svc.store(a))
    return a


@pytest.mark.usefixtures("setup_rest_svc_test")
class TestApplyPotentialLinkScope:

    def _svc(self, event_loop, rest_svc, data_svc, app_svc, file_svc):
        """Takes the fixtures -> a RestService wired to the given services (event_svc stubbed)."""
        svc = rest_svc(event_loop)
        for name, s in (('app_svc', app_svc), ('data_svc', data_svc), ('file_svc', file_svc),
                        ('event_svc', MagicMock(fire_event=AsyncMock()))):
            svc.add_service(name, s)
        return svc

    def _link(self, event_loop, data_svc, link, paw, lid=None, status=1):
        """Takes a paw (and optionally an id) -> a new Link for ability 456 with that paw and status."""
        ability = event_loop.run_until_complete(data_svc.locate('abilities', match=dict(ability_id='456')))[0]
        lnk = link(command='', paw=paw, ability=ability, executor=list(ability.executors)[0], id=lid or _uid('lnk'))
        lnk.status = status
        return lnk

    def _op(self, event_loop, data_svc, operation, adversary, access, *links):
        """Stores a NEW running operation with `access` whose chain holds `links`."""
        op = operation(name=_uid('op'), agents=[], adversary=adversary(), id=_uid('op'), access=access,
                       state='running')
        for lnk in links:
            op.add_link(lnk)
        event_loop.run_until_complete(data_svc.store(op))
        return op

    def _apply(self, event_loop, svc, lnk, access):
        return event_loop.run_until_complete(svc.apply_potential_link(lnk, access=access))

    @staticmethod
    def _snapshot(op):
        return [(id(lnk), lnk.id, lnk.paw, lnk.status) for lnk in op.chain]

    def test_same_team_applies_other_team_denied(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                 contact_svc, agent, link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        blue = _store_agent(event_loop, data_svc, agent, 'blue')
        red = _store_agent(event_loop, data_svc, agent, 'red')
        own = self._link(event_loop, data_svc, link, blue.paw)
        op = self._op(event_loop, data_svc, operation, adversary, svc.Access.BLUE, own)
        blue_access = _acc(svc, 'BLUE')

        # same team: a link for the caller's own agent is applied and reaches that agent
        same = self._link(event_loop, data_svc, link, blue.paw, lid=own.id, status=EXECUTE)
        assert self._apply(event_loop, svc, same, blue_access) == own.id
        assert op.chain[-1] is same
        assert own.id in [i.id for i in event_loop.run_until_complete(contact_svc._get_instructions(blue))]
        assert same.collect is not None and own.collect is None   # the applied EXECUTE link was the one delivered

        # other team: the same request naming the other team's agent is refused
        foreign = self._link(event_loop, data_svc, link, red.paw, lid=own.id, status=EXECUTE)
        with pytest.raises(web.HTTPForbidden):
            self._apply(event_loop, svc, foreign, blue_access)

        # The operation check also refuses the other team's own caller.
        with pytest.raises(web.HTTPForbidden):
            self._apply(event_loop, svc, foreign, _acc(svc, 'RED'))

        # trusted in-process path (access=None) is unchanged: no caller to scope by
        assert self._apply(event_loop, svc, foreign, None) == own.id
        assert op.chain[-1] is foreign

    def test_denied_apply_leaves_state_unchanged(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                 contact_svc, agent, link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        blue = _store_agent(event_loop, data_svc, agent, 'blue')
        red = _store_agent(event_loop, data_svc, agent, 'red')
        own = self._link(event_loop, data_svc, link, blue.paw)
        op = self._op(event_loop, data_svc, operation, adversary, svc.Access.BLUE, own)
        before, red_links_before = self._snapshot(op), list(red.links)

        body = {k: v for k, v in own.display.items() if k not in _NOT_LOADABLE}
        body.update(paw=red.paw, status=EXECUTE, command=svc.encode_string('whoami'))
        submitted_link = _Link.load(body)   # what PUT /api/rest index 'link' builds from a client's display dict
        with pytest.raises(web.HTTPForbidden):
            self._apply(event_loop, svc, submitted_link, _acc(svc, 'BLUE'))

        assert self._snapshot(op) == before
        assert red.links == red_links_before
        assert own.id not in [i.id for i in event_loop.run_until_complete(contact_svc._get_instructions(red))]

    def test_unknown_paw_and_empty_access_denied(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                 agent, link, operation, adversary):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        blue = _store_agent(event_loop, data_svc, agent, 'blue')
        own = self._link(event_loop, data_svc, link, blue.paw)
        op = self._op(event_loop, data_svc, operation, adversary, svc.Access.BLUE, own)
        before = self._snapshot(op)

        # A paw with no registered agent is refused because an agent may register with it later.
        ghost = self._link(event_loop, data_svc, link, _uid('nopaw'), lid=own.id, status=EXECUTE)
        with pytest.raises(web.HTTPForbidden):
            self._apply(event_loop, svc, ghost, _acc(svc, 'BLUE'))
        # an empty access is refused, as in _get_authorized_link
        same = self._link(event_loop, data_svc, link, blue.paw, lid=own.id, status=EXECUTE)
        for empty in ({}, dict(access=())):
            with pytest.raises(web.HTTPForbidden):
                self._apply(event_loop, svc, same, empty)
        assert self._snapshot(op) == before


@pytest.mark.usefixtures("setup_rest_svc_test")
class TestOperationAgentScope:

    def _svc(self, event_loop, rest_svc, data_svc, app_svc, file_svc):
        svc = rest_svc(event_loop)
        for name, s in (('app_svc', app_svc), ('data_svc', data_svc), ('file_svc', file_svc)):
            svc.add_service(name, s)
        event_loop.run_until_complete(data_svc.store(
            Planner(name='atomic', planner_id='pe-atomic', module='app.planners.atomic', params={},
                    description='atomic')))
        event_loop.run_until_complete(data_svc.store(Source(id='pe-basic', name='basic', facts=[])))
        return svc

    def _teams(self, event_loop, data_svc, agent):
        """Stores a new red and a new blue agent -> (red, blue)."""
        return _store_agent(event_loop, data_svc, agent, 'red'), _store_agent(event_loop, data_svc, agent, 'blue')

    @staticmethod
    def _paws(agents):
        return {a.paw for a in agents}

    def _assert_team_only(self, agents, team, member, outsider):
        assert agents and all(a.access == team for a in agents)
        assert member.paw in self._paws(agents)
        assert outsider.paw not in self._paws(agents)

    def test_legacy_create_takes_only_the_callers_team(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                       agent):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        red, blue = self._teams(event_loop, data_svc, agent)
        blue_op = event_loop.run_until_complete(svc._build_operation_object(_acc(svc, 'BLUE'),
                                                                            dict(name='pe2-blue', group='')))
        assert blue_op.access == svc.Access.BLUE
        self._assert_team_only(blue_op.agents, svc.Access.BLUE, blue, red)
        red_op = event_loop.run_until_complete(svc._build_operation_object(_acc(svc, 'RED'),
                                                                           dict(name='pe2-red', group='')))
        self._assert_team_only(red_op.agents, svc.Access.RED, red, blue)
        # a group label holding only the other team's agents gives the caller none of them
        named = event_loop.run_until_complete(svc._build_operation_object(_acc(svc, 'BLUE'),
                                                                          dict(name='pe2-named', group='red')))
        assert named.agents == []
        assert red.access == svc.Access.RED and red in event_loop.run_until_complete(
            data_svc.locate('agents', match=dict(paw=red.paw)))   # the denied agent is untouched

    def test_legacy_schedule_task_takes_only_the_callers_team(self, event_loop, rest_svc, data_svc, app_svc,
                                                              file_svc, agent):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        red, blue = self._teams(event_loop, data_svc, agent)
        name = _uid('pe2-sched')
        event_loop.run_until_complete(svc.create_schedule(_acc(svc, 'BLUE'), dict(
            operation=dict(name=name, group=''), schedule=dict(hour=3, minute=4))))
        stored = next(s for s in event_loop.run_until_complete(data_svc.locate('schedules')) if s.task.name == name)
        event_loop.run_until_complete(data_svc.remove('schedules', dict(id=stored.id)))
        assert stored.task.access == svc.Access.BLUE
        self._assert_team_only(stored.task.agents, svc.Access.BLUE, blue, red)

    def test_v2_setup_takes_only_the_callers_team(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                  knowledge_svc, agent):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        red, blue = self._teams(event_loop, data_svc, agent)
        manager = OperationApiManager(dict(data_svc=data_svc, file_svc=file_svc, knowledge_svc=knowledge_svc,
                                           rest_svc=svc))
        op = event_loop.run_until_complete(manager.setup_operation(dict(name='pe2-v2', group=''), _acc(svc, 'BLUE')))
        assert op.access == svc.Access.BLUE
        self._assert_team_only(op.agents, svc.Access.BLUE, blue, red)

    def test_refresh_keeps_team_scope_and_trusted_ops_unchanged(self, event_loop, rest_svc, data_svc, app_svc,
                                                                file_svc, agent):
        svc = self._svc(event_loop, rest_svc, data_svc, app_svc, file_svc)
        red, blue = self._teams(event_loop, data_svc, agent)
        services = svc.get_services()
        # a new agent's beacon refreshes every unfinished operation whose group is empty or matches
        blue_op = Operation(name='pe2-refresh', agents=[blue], access=svc.Access.BLUE, group='')
        event_loop.run_until_complete(blue_op.update_operation_agents(services))
        self._assert_team_only(blue_op.agents, svc.Access.BLUE, blue, red)
        assert blue_op.access == svc.Access.BLUE
        # in-process operations without a team (HIDDEN, as the training plugin creates; APP, no access given)
        # keep the group-only selection
        hidden = Operation(name='pe2-hidden', access=svc.Access.HIDDEN, group='red')
        event_loop.run_until_complete(hidden.update_operation_agents(services))
        assert red.paw in self._paws(hidden.agents) and blue.paw not in self._paws(hidden.agents)
        unscoped = Operation(name='pe2-app', group='')
        event_loop.run_until_complete(unscoped.update_operation_agents(services))
        assert {red.paw, blue.paw} <= self._paws(unscoped.agents)


@pytest.mark.usefixtures("setup_rest_svc_test")
class TestScheduledRunScope:

    def test_v2_schedule_runs_with_its_owners_team(self, event_loop, rest_svc, data_svc, file_svc, knowledge_svc,
                                                   agent):
        svc = rest_svc(event_loop)
        svc.add_service('data_svc', data_svc)
        event_loop.run_until_complete(data_svc.store(
            Planner(name='atomic', planner_id='pe-atomic', module='app.planners.atomic', params={},
                    description='atomic')))
        event_loop.run_until_complete(data_svc.store(Source(id='pe-basic', name='basic', facts=[])))
        red, blue = _store_agent(event_loop, data_svc, agent, 'red'), _store_agent(event_loop, data_svc, agent, 'blue')
        # create it the way POST /api/v2/schedules does: the stored schedule holds the owner's access, while its
        # task comes back from the OperationSchema round trip with no access of its own (APP)
        api = ScheduleApi(dict(data_svc=data_svc, file_svc=file_svc, knowledge_svc=knowledge_svc, rest_svc=svc,
                               auth_svc=MagicMock()))
        created = event_loop.run_until_complete(api._create_and_dump_schedule(
            dict(schedule='* * * * *', task=dict(name='pe2-v2-sched', group='')), _acc(svc, 'BLUE')))
        schedule = event_loop.run_until_complete(data_svc.locate('schedules', match=dict(id=created.id)))[0]
        assert schedule.access == svc.Access.BLUE and schedule.task.access == svc.Access.APP
        app, construction_loop = _build_app_svc_before_loop(event_loop)
        started = []

        async def fake_run(op, services):
            started.append(op)

        try:
            with mock.patch.object(Operation, 'run', fake_run):
                with mock.patch('app.service.app_svc.asyncio.sleep', new=mock.AsyncMock(side_effect=_StopScheduler)):
                    with pytest.raises(_StopScheduler):
                        event_loop.run_until_complete(app.run_scheduler())
                event_loop.run_until_complete(asyncio.sleep(0))
        finally:
            construction_loop.close()
            event_loop.run_until_complete(data_svc.remove('schedules', dict(id=schedule.id)))
            for op in started:
                event_loop.run_until_complete(data_svc.remove('operations', dict(id=op.id)))
        assert len(started) == 1
        assert started[0].access == svc.Access.BLUE
        assert all(a.access == svc.Access.BLUE for a in started[0].agents)
        assert blue.paw in {a.paw for a in started[0].agents} and red.paw not in {a.paw for a in started[0].agents}


@pytest.mark.usefixtures("setup_rest_svc_test")
class TestPotentialLinkListingScope:

    def test_other_teams_paw_lists_nothing(self, event_loop, rest_svc, data_svc, planning_svc, knowledge_svc, agent,
                                           operation):
        svc = rest_svc(event_loop)
        for name, s in (('data_svc', data_svc), ('planning_svc', planning_svc), ('knowledge_svc', knowledge_svc)):
            svc.add_service(name, s)
        # a BLUE operation offers BLUE abilities; this one has a windows psh executor, so each agent below gets
        # one potential link from it
        ability = Ability(ability_id=_uid('ab'), name='pe3', access=svc.Access.BLUE,
                          executors=[Executor(name='psh', platform='windows', command='whoami')])
        event_loop.run_until_complete(data_svc.store(ability))
        own = agent(sleep_min=1, sleep_max=2, watchdog=0, paw=_uid('paw'), group='blue', platform='windows',
                    executors=['psh'])
        other = agent(sleep_min=1, sleep_max=2, watchdog=0, paw=_uid('paw'), group='red', platform='windows',
                      executors=['psh'])
        for a in (own, other):
            event_loop.run_until_complete(data_svc.store(a))
        adversary = event_loop.run_until_complete(data_svc.locate('adversaries', match=dict(adversary_id='123')))[0]
        source = event_loop.run_until_complete(data_svc.locate('sources', match=dict(id='123')))[0]
        op = operation(name=_uid('op'), agents=[own], adversary=adversary, id=_uid('op'), source=source,
                       access=svc.Access.BLUE)
        event_loop.run_until_complete(data_svc.store(op))

        def listed(paw, access):
            return event_loop.run_until_complete(svc.get_potential_links(op.id, paw, access=access))['links']

        try:
            blue = _acc(svc, 'BLUE')
            own_links = listed(own.paw, blue)
            assert own_links and all(lnk['paw'] == own.paw for lnk in own_links)
            # On the caller's operation, both an unassigned paw and another team's paw yield an empty list.
            assert listed(other.paw, blue) == [] == listed(_uid('nopaw'), blue)
            # the trusted in-process path (access=None) is unchanged
            trusted = listed(other.paw, None)
            assert trusted and {lnk['paw'] for lnk in trusted} == {other.paw}
        finally:
            event_loop.run_until_complete(data_svc.remove('operations', dict(id=op.id)))
            event_loop.run_until_complete(data_svc.remove('abilities', dict(ability_id=ability.ability_id)))
            for a in (own, other):
                event_loop.run_until_complete(data_svc.remove('agents', dict(paw=a.paw)))
