import pytest

from app.objects.secondclass.c_goal import Goal
from app.objects.c_objective import Objective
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
        ('<', ['9']), ('<=', ['9', '10']), ('>', ['100']), ('>=', ['10', '100']), ('==', ['10']), ('in', ['10', '100'])])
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
