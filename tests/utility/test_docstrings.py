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

import importlib
import inspect
import io
import re
from pathlib import Path

from docutils.core import publish_doctree

ROOT = Path(__file__).parents[2]


def public_docstrings():
    """Every docstring that the API pages of the manual show, which is every one of app without a leading underscore."""
    for path in sorted((ROOT / 'app').rglob('*.py')):
        module = importlib.import_module('.'.join(path.relative_to(ROOT).with_suffix('').parts).removesuffix('.__init__'))
        yield module.__name__, module.__doc__
        for name, member in vars(module).items():
            if getattr(member, '__module__', None) == module.__name__ and not name.startswith('_'):
                if inspect.isclass(member) or inspect.isfunction(member):
                    yield '%s.%s' % (module.__name__, name), vars(member).get('__doc__', member.__doc__)
                for child, value in vars(member).items() if inspect.isclass(member) else ():
                    value = getattr(value, 'fget', getattr(value, '__func__', value))
                    if inspect.isfunction(value) and not child.startswith('_'):
                        yield '%s.%s.%s' % (module.__name__, name, child), value.__doc__


class TestDocstrings:

    def test_the_manual_can_show_every_docstring(self):
        """The manual builds its API pages from these texts; a wrong indentation there is an error in its build."""
        texts, wrong = {name: inspect.cleandoc(text) for name, text in public_docstrings() if text}, {}
        assert len(texts) > 150
        for name, text in texts.items():
            messages = io.StringIO()
            publish_doctree(text, settings_overrides=dict(warning_stream=messages, report_level=3, halt_level=5))
            # Sphinx adds roles and directives that docutils alone does not know.
            errors = [line for line in messages.getvalue().splitlines() if re.search(r'\((ERROR|SEVERE)/', line) and
                      not re.search('Unknown (interpreted text role|directive type)', line)]
            if errors:
                wrong[name] = errors
        assert wrong == {}
