import importlib
import inspect
import pathlib

from app.utility.base_object import BaseObject


class TestRestoredObjects:
    """An object that an older version saved lacks the fields added since, because restored objects skip __init__. The value
    on its class stands in for such a field, for every restored object at once."""

    @staticmethod
    def _get_classes():
        root = pathlib.Path(inspect.getfile(BaseObject)).parents[2]
        modules = [importlib.import_module('.'.join(path.relative_to(root).with_suffix('').parts))
                   for path in (root / 'app' / 'objects').rglob('c_*.py')]
        return {cls for module in modules for _, cls in inspect.getmembers(module, inspect.isclass) if issubclass(cls, BaseObject)}

    def test_no_object_can_change_the_default_of_another(self):
        classes = self._get_classes()
        assert len(classes) > 20, 'The classes were not found.'
        shared = ['%s.%s' % (cls.__name__, name) for cls in classes for name, value in vars(cls).items()
                  if name.islower() and not name.startswith('__') and isinstance(value, (list, dict, set, bytearray, BaseObject))]
        assert not shared, 'One object that changes this value in place changes it for all of them.'
