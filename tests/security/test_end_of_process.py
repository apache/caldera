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

"""Where the app expects that something ends the process, something there can.

The places are found in the source. The other way round, an app that no longer ends the process in some function no longer
has to be prepared for it.
"""

import ast
from pathlib import Path

ENDS = {'exit', 'quit', 'sys.exit', 'SystemExit'}


def _names(nodes):
    return {ast.unparse(node).split('(')[0] for node in nodes if node}


def _parameters(function):
    return {argument.arg for argument in (*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs)}


def test_only_what_can_end_the_process_is_caught():
    """An "except SystemExit" stands around a call of a function in the app that ends the process, or around code from
    outside (a "yield", or a call of what the function was given)."""
    trees = {str(path): ast.parse(path.read_text(encoding='utf-8')) for path in (Path(__file__).parents[2] / 'app').rglob('*.py')}
    functions = [node for tree in trees.values() for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    ending = {function.name for function in functions
              if ENDS & _names([node.func for node in ast.walk(function) if isinstance(node, ast.Call)]
                               + [node.exc for node in ast.walk(function) if isinstance(node, ast.Raise)])}
    prepared, needless = 0, []
    for name, tree in trees.items():
        given = {id(call) for function in ast.walk(tree) if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
                 for call in ast.walk(function) if isinstance(call, ast.Call) and getattr(call.func, 'id', '') in _parameters(function)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Try) and any('SystemExit' in ast.unparse(handler.type) for handler in node.handlers if handler.type):
                prepared += 1
                inside = [part for statement in node.body for part in ast.walk(statement)]
                called = {getattr(part.func, 'attr', getattr(part.func, 'id', '')) for part in inside if isinstance(part, ast.Call)}
                if not called & ending and not any(isinstance(part, ast.Yield) or id(part) in given for part in inside):
                    needless.append((name, node.lineno))
    assert needless == []
    assert len(trees) >= 90 and prepared >= 1
