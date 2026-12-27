from unittest import mock

from app.objects.c_source import Adjustment, Source, SourceSchema
from app.service.planning_svc import PlanningService


def test_source_keeps_adjustments():
    adjustments = {'ability': {'host.file.path': [{'value': 'v', 'offset': 2}]}}
    loaded = SourceSchema().load(dict(id='1', name='s', adjustments=adjustments))
    ram = dict(sources=[])
    Source(id='1', name='s').store(ram)
    loaded.store(ram)
    stored = ram['sources'][0]
    assert [a.offset for a in stored.adjustments] == [2]
    assert [a.offset for a in SourceSchema().load(SourceSchema().dump(stored)).adjustments] == [2]


async def test_adjustment_applies_only_when_the_operation_has_the_fact():
    present = Adjustment(ability_id='ability', trait='t', value='present', offset=1)
    absent = Adjustment(ability_id='ability', trait='t', value='absent', offset=1)
    operation = mock.MagicMock()
    operation.source.adjustments = [present, absent]
    operation.has_fact = mock.AsyncMock(side_effect=lambda trait, value: value == 'present')
    link = mock.MagicMock()
    link.ability.ability_id = 'ability'
    await PlanningService._apply_adjustments(operation, [link])
    link.visibility.apply.assert_called_once_with(present)
