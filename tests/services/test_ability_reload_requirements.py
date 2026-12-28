import asyncio
import os

import yaml

from app.service.data_svc import DataService
from app.service.app_svc import AppService
from app.utility.base_world import BaseWorld

REQUIREMENT = {'plugins.stockpile.app.requirements.paw_provenance': [{'source': 'host.user.name'}]}


def ability(command, requirements):
    return [dict(id='reload-test', name='reload test', description='d', tactic='discovery',
                 technique=dict(attack_id='T1033', name='System Owner/User Discovery'),
                 platforms=dict(linux=dict(sh=dict(command=command))), requirements=requirements)]


def write(path, data):
    with open(path, 'w') as f:
        yaml.dump(data, f)


class TestAbilityReload:

    async def test_reload_updates_requirements(self, tmp_path):
        data_svc = DataService()
        path = str(tmp_path / 'discovery.yml')
        write(path, ability('echo #{host.user.name}', []))
        await data_svc.load_ability_file(path, BaseWorld.Access.RED)

        write(path, ability('echo new #{host.user.name}', [REQUIREMENT]))
        await data_svc.load_ability_file(path, BaseWorld.Access.RED)

        stored = (await data_svc.locate('abilities', dict(ability_id='reload-test')))[0]
        assert next(stored.executors).command == 'echo new #{host.user.name}'
        assert [r.module for r in stored.requirements] == list(REQUIREMENT)

    async def test_file_refresh_updates_requirements(self, tmp_path, monkeypatch):
        """The background refresh that ability_refresh configures."""
        monkeypatch.chdir(tmp_path)
        os.makedirs('data/abilities/discovery')
        path = 'data/abilities/discovery/reload-test.yml'
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', dict(ability_refresh=1))
        data_svc = DataService()
        app_svc = AppService(None)
        write(path, ability('echo #{host.user.name}', []))
        await data_svc.load_ability_file(path, BaseWorld.Access.RED)
        write(path, ability('echo new #{host.user.name}', [REQUIREMENT]))
        task = asyncio.get_running_loop().create_task(app_svc.watch_ability_files())
        for _ in range(3):
            os.utime(path)
            await asyncio.sleep(0.7)
        task.cancel()

        stored = (await data_svc.locate('abilities', dict(ability_id='reload-test')))[0]
        assert next(stored.executors).command == 'echo new #{host.user.name}'
        assert [r.module for r in stored.requirements] == list(REQUIREMENT)
