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

import copy

import marshmallow as ma
import pytest

from app.objects.secondclass.c_goal import Goal
from app.objects.c_objective import Objective, ObjectiveSchema
from app.objects.secondclass.c_fact import Fact


class TestGoal:

    def test_satisfied(self):
        test_goal = Goal(target='target', value='value', count=1)
        assert test_goal.satisfied() is False
        assert test_goal.satisfied(all_facts=[Fact(trait='target', value='value')]) is True

    def test_multi_satisfied(self):
        test_goal = Goal(target='target', value='value', count=3)
        test_fact = Fact(trait='target', value='value')
        assert test_goal.satisfied(all_facts=[test_fact]) is False
        assert test_goal.satisfied(all_facts=[test_fact, test_fact, test_fact]) is True

    def test_operators(self):
        test_goal1 = Goal(target='target', value=2, count=1, operator='<')
        test_goal2 = Goal(target='target', value=2, count=1, operator='>=')
        test_goal3 = Goal(target='target', value='tes', count=1, operator='in')
        test_goal4 = Goal(target='target', value='', count=3, operator='*')
        test_facta = Fact(trait='target', value=1)
        test_factb = Fact(trait='target', value=2)
        test_factc = Fact(trait='target', value='test')
        assert test_goal1.satisfied(all_facts=[test_facta]) is True
        assert test_goal2.satisfied(all_facts=[test_facta]) is False
        assert test_goal2.satisfied(all_facts=[test_facta, test_factb]) is True
        assert test_goal3.satisfied(all_facts=[test_factc]) is True
        assert test_goal4.satisfied(all_facts=[test_facta, test_factb, test_factc]) is True

    @pytest.mark.parametrize('operator, met_by', [
        ('<', ['9']), ('<=', ['9', '10']), ('>', ['100']), ('>=', ['10', '100']), ('==', ['10']), ('=', ['10']), ('in', ['10', '100']),
        ('=>', ['10'])])  # An unknown operator in a running operation that an older version saved.
    def test_fact_value_is_compared_with_goal_value(self, operator, met_by):
        """A goal reads as "target operator value", and numbers are compared as numbers: 9 is below 10."""
        for found in ('9', '10', '100'):
            for fact_value in (found, int(found)):
                goal = Goal(target='target', value='10', count=1, operator=operator)
                assert goal.satisfied([Fact(trait='target', value=fact_value)]) is (found in met_by)

    @pytest.mark.parametrize('operator', ['<', '>', '<=', '>='])
    @pytest.mark.parametrize('goal_value, fact_value', [
        ('5', 'admin'), ('admin', '5'), ('a', 'b'), ('b', 'a'), ('5', ''), ('5', None), ('5', 'nan'), ('5', '-inf'),
        ('5', 'inf'), ('5', True)])
    def test_values_that_are_not_numbers_do_not_meet_a_number_goal(self, operator, goal_value, fact_value):
        goal = Goal(target='target', value=goal_value, count=1, operator=operator)
        assert goal.satisfied([Fact(trait='target', value=fact_value)]) is False

    def test_fact_without_a_value(self):
        fact = Fact(trait='target', value=None)
        assert Goal(target='target', value='on', count=1, operator='in').satisfied([fact]) is False
        assert Goal(target='target', value='', count=1, operator='==').satisfied([fact]) is False
        assert Goal(target='target', value='', count=1, operator='*').satisfied([fact]) is True

    def test_goals_satisfied(self):
        test_goal1 = Goal(target='target', value='value', count=1)
        test_goal2 = Goal(target='target2', value='value2', count=1)
        test_facta = Fact(trait='target', value='value')
        test_factb = Fact(trait='target2', value='value2')
        multi = Objective(id='123', name='test', goals=[test_goal1, test_goal2])
        assert multi.completed([test_facta]) is False
        assert multi.completed([test_facta, test_factb]) is True

    def test_goals_percent(self):
        test_goal1 = Goal(target='target', value='value', count=1)
        test_goal2 = Goal(target='target2', value='value2', count=1)
        test_fact = Fact(trait='target', value='value')
        multi = Objective(id='123', name='test', goals=[test_goal1, test_goal2])
        assert multi.completed([test_fact]) is False
        assert multi.percentage == 50

    @pytest.mark.parametrize('met', [(0,), (1,), (2,), (0, 2), (0, 1, 2)])
    def test_every_goal_shows_its_progress(self, met):
        goals = [Goal(target='target%d' % i, value='value', count=1) for i in range(3)]
        objective = Objective(id='123', name='test', goals=goals)
        facts = [Fact(trait='target%d' % i, value='value') for i in met]
        assert objective.completed(facts) is (len(met) == 3)
        assert objective.percentage == pytest.approx(100 * len(met) / 3)
        assert [list(goal.met_by) for goal in goals] == [[f for f in facts if f.trait == goal.target] for goal in goals]

    def test_proof_shows_partial_progress_and_stays_once_the_goal_is_reached(self):
        goal = Goal(target='target', value='value', count=2)
        facts = [Fact(trait='target', value='value'), Fact(trait='target', value='value')]
        goal.satisfied(facts[:1])
        assert (goal.achieved, goal.met_by) == (False, facts[:1])
        goal.satisfied([])
        assert (goal.achieved, goal.met_by) == (False, [])
        goal.satisfied(facts)
        goal.satisfied([])
        goal.satisfied()
        assert (goal.achieved, goal.met_by) == (True, facts)

    def test_objective_without_goals_is_not_completed(self):
        objective = Objective(id='123', name='test')
        assert objective.completed([Fact(trait='target', value='value')]) is False
        assert objective.run_every_step is True

    def test_run_every_step_marks_only_objectives_that_cannot_be_completed(self):
        real_goal = Goal(target='target', value='value', count=1)
        assert Objective(name='default', goals=[Goal()]).display['run_every_step'] is True
        assert Objective(name='default', goals=[real_goal]).display['run_every_step'] is False
        assert Objective(name='test', goals=[Goal(), real_goal]).display['run_every_step'] is False


class TestLimits:

    @pytest.mark.parametrize('limits', [{}, dict(max_steps=1), dict(max_minutes=1), dict(max_steps=10, max_minutes=60)])
    def test_limits_survive_a_round_trip(self, limits):
        objective = ObjectiveSchema().load(dict(id='123', name='test', goals=[], limits=limits))
        assert objective.limits == limits
        assert ObjectiveSchema().load(objective.display).limits == limits

    @pytest.mark.parametrize('limits', [
        None, '', 10, [], dict(max_steps=0), dict(max_steps=-1), dict(max_steps='ten'), dict(max_steps='10'),
        dict(max_steps=1.5), dict(max_steps=True), dict(max_steps=None), dict(max_minutes=0), dict(max_step=10),
        dict(max_steps=10, max_hosts=2)])
    def test_limits_that_cannot_be_read_are_refused(self, limits):
        with pytest.raises(ma.ValidationError):
            ObjectiveSchema().load(dict(id='123', name='test', limits=limits))

    def test_store_updates_and_removes_limits(self):
        ram = dict(objectives=[])
        objective = Objective(id='123', name='test', limits=dict(max_steps=5))
        objective.access = objective.Access.RED
        stored = objective.store(ram)
        Objective(id='123', name='test', limits=dict(max_steps=3)).store(ram)
        assert stored.limits == dict(max_steps=3)
        Objective(id='123', name='test').store(ram)
        assert stored.limits == {}

    def test_objects_of_an_older_version_have_no_limits_and_no_proof(self):
        """Objects that are restored from a saved state skip __init__ and only have the fields of that version."""
        objective, goal = copy.copy(Objective(id='123', name='test', goals=[])), Goal(target='target', count=1)
        del objective.__dict__['limits']
        goal.__dict__.pop('met_by', None)
        objective.goals = [goal]
        assert objective.display['limits'] == {}
        assert list(goal.met_by) == []
        assert objective.completed([]) is False
