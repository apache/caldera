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
import posixpath
import re

import yaml

from app.utility.base_world import BaseWorld
from app.utility.config_util import MAX_NAME_BYTES

FILE_TYPE = '.yml'
# what a folder cannot be called on Windows: a character with another meaning, a dot or blank at the end, the name of a device
NO_WINDOWS_FOLDER = re.compile(r'.*[\x00-\x1f"*:<>?\\|].*|.*[. ]|(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(COM|LPT)[1-9\xb9\xb2\xb3]) *(\..*)?', re.DOTALL | re.IGNORECASE)


def can_be_file_name(name: str) -> bool:
    """Tell if one file or folder can have this name. Ask it before a text from a request becomes one."""
    try:
        size = len(os.fsencode(name))
    except UnicodeEncodeError:
        return False
    return size <= MAX_NAME_BYTES and name not in ('', '.', '..') and os.path.basename(name) == name and '\0' not in name


def agent_folder(name: str) -> str:
    """
    Name the folder for the files of an agent. It is the same on every system, and it is always inside the folder for all files.
    :param name: how the agent names itself, '<host>-<paw>' or only its paw
    :return: the path in the folder for all files, with '/' between its parts
    :raises: ValueError if the server runs on Windows and no folder can have the name there
    """
    folder = posixpath.normpath('/' + name).lstrip('/')
    if os.name == 'nt' and any(NO_WINDOWS_FOLDER.fullmatch(part) for part in folder.split('/')):
        raise ValueError('No folder can have the name of this agent: %.100r' % name)
    return folder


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
