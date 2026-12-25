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

import collections
import copy
import importlib
import inspect
import pathlib

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from tests.wrong_kinds import make_example


def find_classes():
    """Every class whose objects are stored on their own."""
    modules = [importlib.import_module('app.objects.' + path.stem)
               for path in pathlib.Path(inspect.getfile(FirstClassObjectInterface)).parents[1].glob('c_*.py')]
    return [cls for module in modules for cls in vars(module).values()
            if inspect.isclass(cls) and issubclass(cls, FirstClassObjectInterface) and cls.__module__ == module.__name__]


def make_values(cls):
    """Values for every field, or for every argument of a class whose objects are not loaded from data."""
    if cls.schema and 'load' not in vars(cls) and cls.schema._hooks.get('post_load'):
        return cls.load, make_example(cls.load_schema or cls.schema)
    concrete = type(cls.__name__, (cls,), dict.fromkeys(cls.__abstractmethods__))
    return lambda values: concrete(**values), {name: name for name in inspect.signature(cls).parameters}


class TestStore:

    def test_an_object_never_takes_the_place_of_another(self):
        """Two objects of a class that differ in one text only, for each of its texts. If that makes them two objects, both are stored
        and the first one stays as it was."""
        classes, pairs, faults = find_classes(), 0, []
        for cls in classes:
            make, values = make_values(cls)
            for name in [name for name, value in values.items() if isinstance(value, str)]:
                try:
                    first, second = make(copy.deepcopy(values)), make(copy.deepcopy({**values, name: 'other ' + name}))
                except (ma.ValidationError, KeyError, ValueError):
                    continue  # a text that has to be one of a few
                if first.unique == second.unique:
                    continue
                pairs += 1
                ram = collections.defaultdict(list)
                first.store(ram)
                before = dict(vars(first))
                second.store(ram)
                [stored] = ram.values()
                if [id(obj) for obj in stored] != [id(first), id(second)] or vars(first) != before:
                    faults.append('%s with another %s: %d stored' % (cls.__name__, name, len(stored)))
        assert len(classes) >= 11 and pairs >= 11, 'Fewer than on the day this test was written: %d, %d' % (len(classes), pairs)
        assert not faults, '\n'.join(faults)

    def test_an_object_that_is_stored_again_belongs_to_the_newer_plugin(self):
        """Every class whose objects know the plugin that they come from: a plugin that is turned off or on takes its own objects with it."""
        classes = []
        for cls in find_classes():
            make, values = make_values(cls)
            first, second = make(copy.deepcopy(values)), make(copy.deepcopy(values))
            if not hasattr(first, 'plugin'):
                continue
            classes.append(cls.__name__)
            first.plugin, second.plugin = 'first', 'second'
            ram = collections.defaultdict(list)
            first.store(ram)
            assert second.store(ram).plugin == 'second', cls.__name__
            assert [obj.plugin for stored in ram.values() for obj in stored] == ['second'], cls.__name__
        assert len(classes) >= 5, 'Fewer than on the day this test was written: %s' % classes
