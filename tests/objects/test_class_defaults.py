import importlib
import inspect
from pathlib import Path

import marshmallow as ma

from app.utility.base_object import BaseObject

ROOT = Path(__file__).parents[2]


def stored_classes():
    modules = [importlib.import_module('.'.join(path.relative_to(ROOT).with_suffix('').parts))
               for path in (ROOT / 'app' / 'objects').rglob('c_*.py')]
    return sorted({cls for module in modules for _, cls in inspect.getmembers(module, inspect.isclass)
                   if issubclass(cls, BaseObject) and cls.__module__.startswith('app.objects')}, key=lambda cls: cls.__name__)


class TestClassDefaults:

    def test_no_class_default_can_be_changed_through_one_object(self):
        """An object restored from an older saved state skips the constructor and uses the default on its class.

        All restored objects share that default, so a list or dict there would leak from one object to the others.
        """
        subjects = [(cls, name, value) for cls in stored_classes() for name, value in vars(cls).items()
                    if name.islower() and not name.startswith('_') and not callable(value)
                    and not isinstance(value, (property, classmethod, staticmethod, ma.Schema))]
        assert len(stored_classes()) > 20
        assert {'Link', 'Operation', 'Planner'} <= {cls.__name__ for cls, _, _ in subjects}
        assert [(cls.__name__, name) for cls, name, value in subjects if isinstance(value, (list, dict, set))] == []
