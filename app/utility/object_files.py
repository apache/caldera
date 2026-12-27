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

import logging
import os

import yaml

from app.utility.base_world import BaseWorld
from app.utility.config_util import MAX_NAME_BYTES

FILE_TYPE = '.yml'


def can_be_file_name(name: str) -> bool:
    """Tell if one file or folder can have this name. Ask it before a text from a request becomes one."""
    try:
        size = len(os.fsencode(name))
    except UnicodeEncodeError:
        return False
    return size <= MAX_NAME_BYTES and name not in ('', '.', '..') and os.path.basename(name) == name and '\0' not in name


async def find_object_file(file_svc, object_id: str, ram_key: str) -> str | None:
    """Find the file of a stored object, None if it has none. The file is named after the id, and an id that ends with the file type
    can be the whole name. Such a file counts only if it holds this id, because it can be the one of the object without the ending."""
    _, file_path = await file_svc.find_file_path(object_id + FILE_TYPE, location=ram_key)
    if not file_path and object_id.endswith(FILE_TYPE):
        _, file_path = await file_svc.find_file_path(object_id, location=ram_key)
        if file_path and not holds_object(file_path, object_id):
            return None
    return file_path


def holds_object(file_path: str, object_id: str) -> bool:
    """Tell if a file holds the object with this id. A file that cannot be read does not."""
    try:
        contents = BaseWorld.strip_yml(file_path)
    except (OSError, ValueError, yaml.YAMLError) as e:
        logging.getLogger('object_files').warning('%s cannot be read: %s', file_path, e)
        return False
    entries = [entry for content in contents for entry in (content if isinstance(content, list) else [content])]
    return any(isinstance(entry, dict) and object_id in [v for k, v in entry.items() if str(k).endswith('_id') or k == 'id']
               for entry in entries)
