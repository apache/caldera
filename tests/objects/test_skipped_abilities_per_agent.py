import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.utility.base_world import BaseWorld


@pytest.fixture
def agents(data_svc):
    BaseWorld.apply_config(name='agents', config=dict(sleep_max=5, sleep_min=5, watchdog=0, untrusted_timer=90))
    return [Agent(paw=paw, host=paw, platform=platform, executors=[executor])
            for paw, platform, executor in (('linux1', 'linux', 'sh'), ('win1', 'windows', 'psh'))]


async def test_manual_link_is_not_skipped_for_other_agent(data_svc, knowledge_svc, agents):
    executor = Executor(name='sh', platform='linux', command='whoami')
    manual = Ability(ability_id='manual', name='manual', executors=[executor])
    await data_svc.store(manual)
    op = Operation(name='op', agents=agents, state='finished', adversary=Adversary(name='empty', atomic_ordering=[]))

    before = await op.get_skipped_abilities_by_agent(data_svc)
    assert before == [dict(linux1=[]), dict(win1=[])]

    # what Add Potential Link does for one agent
    link = Link(command='d2hvYW1p', paw='linux1', ability=manual, executor=executor, status=0)
    link.finish = '2026-12-27T00:00:00Z'
    op.add_link(link)

    after = await op.get_skipped_abilities_by_agent(data_svc)
    assert after == [dict(linux1=[]), dict(win1=[])]
