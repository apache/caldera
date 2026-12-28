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

import asyncio
import contextlib
import errno
import logging
import os
import pathlib
import re
import secrets
import shutil
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterator, Optional, Tuple, Union

import jinja2
import yaml

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHashError


CONFIG_MSG_TEMPLATE = jinja2.Template("""
Log into Caldera with the following admin credentials:
    Red:
    {%- if users.red.red %}
        USERNAME: red
        PASSWORD: {{ users.red.red }}
    {%- endif %}
        API_TOKEN: {{ api_key_red }}
    Blue:
    {%- if users.blue.blue %}
        USERNAME: blue
        PASSWORD: {{ users.blue.blue }}
    {%- endif %}
        API_TOKEN: {{ api_key_blue }}
To modify these values, stop Caldera, edit the {{ config_path }} file and start Caldera again.
""")
LOCAL_CONF_PATH = 'conf/local.yml'
PLAIN_NAME = re.compile(r'[a-z0-9_][a-z0-9_.-]{0,127}', re.ASCII | re.IGNORECASE)  # of a setting that may be a part of a command
PLAIN_NAME_RULE = 'a name of letters, digits, ".", "_" and "-", without "." or "-" at its start'
AGENT_NAMES = ('implant_name', 'architecture')  # the settings of new agents that become a part of commands
# the settings that conf/agents.yml got after 5.3.0, each with its shipped value
ADDED_AGENT_SETTINGS = dict(architecture='amd64')
SECRET_OPTIONS = ('api_key_blue', 'api_key_red', 'app.contact.ftp.pword', 'app.contact.tunnel.ssh.user_password',
                  'crypt_salt', 'encryption_key')
HASHED_OPTIONS = ('api_key_blue', 'api_key_red')
# the passwords and tokens of the contacts: no API answer shows them, and they are changed in the config file only
CONTACT_SECRETS = ('app.contact.ftp.pword', 'app.contact.gist', 'app.contact.slack.api_key',
                   'app.contact.tunnel.ssh.host_key_passphrase', 'app.contact.tunnel.ssh.user_password')
# A file cannot be replaced if the server may not change its folder or its owner, or if it is mounted into a
# container as a single file. A full disk is not among these errors: the file has to stay as it is then.
IRREPLACEABLE_ERRORS = (errno.EACCES, errno.EPERM, errno.EROFS, errno.EBUSY, errno.EXDEV)
# Of a file that is not finished; .gitignore, .dockerignore and DATA_FILE_GLOBS name it too. If the server is killed, it stays: a
# fresh start removes it from data/ only, not from the folders of the plugins or of the files that agents send.
NEW_FILE_NAME = '.new_%s.%s'
MAX_NAME_BYTES = 255  # the longest file name that the usual file systems take


def _is_hashed(val):
    """True if val is text that is already an argon2id hash."""
    return isinstance(val, str) and val.startswith('$argon2id$')


def verify_hash(hash_val, target):
    """
    Returns True if the argon2 hash for the target matches hash_val, False otherwise.
    Returns False for None or non-string inputs.
    """
    if not isinstance(hash_val, str) or not isinstance(target, str):
        return False
    ph = PasswordHasher()
    try:
        return ph.verify(hash_val, target)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


class HashChecker:
    """
    Compares passwords or keys with their argon2 hashes. Each comparison takes a while on purpose, so they run in a thread
    of their own, one after the other, and many wrong ones do not hold up the server.
    """
    MAX_WAITING = 50

    def __init__(self):
        """Start a thread for the comparisons, with none waiting yet."""
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix='hash_checker')
        self._waiting = 0

    @property
    def is_busy(self) -> bool:
        """True if so many wait that a caller should be refused, because they come in faster than they are compared."""
        return self._waiting >= self.MAX_WAITING

    async def verify(self, hash_val: Optional[str], target: str) -> bool:
        """verify_hash for code that runs on the event loop"""
        self._waiting += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(self._thread, verify_hash, hash_val, target)
        finally:
            self._waiting -= 1


def _names_in(setting, value):
    """Return the (name, value) pairs of a setting that holds names; none if it is empty.

    :param setting: name of the setting, for the error
    :param value: what the configuration file has under this name
    :raises ValueError: value is something else than a mapping of names to values
    """
    if value and not isinstance(value, dict):
        raise ValueError('The setting %s in the configuration file has to hold names, each with its value' % setting)
    return (value or {}).items()


def each_user(users: Optional[dict]) -> Iterator[Tuple[str, str, Any]]:
    """
    Takes the setting users -> the group, name and password of each user. It may be empty, and so may a group.
    """
    for group, members in _names_in('users', users):
        for username, password in _names_in('users.%s' % group, members):
            yield group, username, password


def is_plain_name(value: Any) -> bool:
    """Whether value is a text that can be part of a command as it is: up to 128 letters, digits, '.', '_' and '-', without '.' or '-' at its start."""
    return isinstance(value, str) and PLAIN_NAME.fullmatch(value) is not None


def add_new_agent_settings(config: Any) -> Any:
    """
    Fill in what a file of an older version lacks, for example after an update that keeps the folder conf/.

    :param config: what the configuration file for agents holds
    :return: these settings, before them each of ADDED_AGENT_SETTINGS that is not there; anything else than a mapping as it is
    """
    return {**ADDED_AGENT_SETTINGS, **config} if isinstance(config, dict) else config


def warn_about_agent_names(config: Any) -> None:
    """
    Takes what the configuration file for agents holds and names each setting in the log that is not a plain name. The
    setting stays as it is.
    """
    for name in AGENT_NAMES:
        if isinstance(config, dict) and name in config and not is_plain_name(config[name]):
            logging.warning('The setting %s in the configuration file for agents is not %s. The server uses it as it is. To change it, '
                            'stop Caldera, edit the file, put the name in quotes and start Caldera again.', name, PLAIN_NAME_RULE)


def _is_plain_credential(setting, val):
    """
    Only a text is a password or key. Nobody can log in with an empty or any other value, so it stays as it is.
    """
    if val is not None and not isinstance(val, str):
        logging.warning('Nobody can log in with %s: its value in the configuration file is not a text. '
                        'Put it in quotes.' % setting)
        return False
    return bool(val) and not _is_hashed(val)


def hash_config_creds(config):
    """
    Hashes the red/blue API keys and any user passwords in the config dictionary.
    Modifies the configuration dictionary parameter.
    Returns True if any values were modified (hashed), False otherwise.
    """
    ph = PasswordHasher()
    any_hashed = False
    for option in HASHED_OPTIONS:
        if _is_plain_credential(option, config.get(option)):
            config[option] = ph.hash(config[option])
            any_hashed = True

    for group, username, password in list(each_user(config.get('users'))):
        if _is_plain_credential('users.%s.%s' % (group, username), password):
            config['users'][group][username] = ph.hash(password)
            any_hashed = True

    return any_hashed


def select_ability_ids(requested, current, abilities, access):
    """
    Takes the ability ids a user asks for, the ids in the setting now, the loaded abilities and the user's access ->
    the ids to put in the setting. A user adds and removes the abilities they can see. An ability in the setting that
    they cannot see stays, at the end if they did not ask for it. Any other id is left out. access=None, the trusted
    in-process path, sees every ability.
    """
    visible = {ability.ability_id for ability in abilities if access is None or ability.access in access['access']}
    unseen = {ability.ability_id for ability in abilities} - visible
    kept = [ability_id for ability_id in current if ability_id in unseen]
    selected = []
    for ability_id in requested:
        if ability_id in kept:
            kept.remove(ability_id)
            selected.append(ability_id)
        elif ability_id in visible:
            selected.append(ability_id)
    return selected + kept


def make_secure_config():
    """Make the settings for a new installation: those of conf/default.yml, with new keys and with new passwords for the users red and blue.

    The keys and passwords are printed once, because API keys and passwords are hashed after that.

    :return: the settings as a dictionary, not written to a file yet
    """
    with open('conf/default.yml', 'r') as fle:
        config = yaml.safe_load(fle)

    for option in SECRET_OPTIONS:
        config[option] = secrets.token_urlsafe()

    config['users'] = dict(red=dict(red=secrets.token_urlsafe()),
                           blue=dict(blue=secrets.token_urlsafe()))

    # Display API keys and user credentials, then hash them. This is the only time they can be read. The console log
    # handler would break each value over two lines in a window of 80 columns, so they are printed directly.
    print(CONFIG_MSG_TEMPLATE.render(config_path=LOCAL_CONF_PATH, **config), flush=True)
    hash_config_creds(config)

    return config


def write_config_file(path: Union[str, os.PathLike], content: str) -> None:
    """Writes the text of a settings file as write_file does. Only the owner of the folder can read a new file."""
    write_file(path, content, for_owner=True)


def write_file(path: Union[str, os.PathLike], content: Union[str, bytes], for_owner: bool = False) -> None:
    """
    Writes a file whole or not at all: beside the file first, then in its place. The file keeps its owner and its access
    rights, and a link stays a link. A file that cannot be replaced is written in place.

    :param path: The file, which is made if it does not exist
    :param content: All of the new content
    :param for_owner: Whether only the owner of the folder can read a new file
    :raises OSError: the file could not be written
    """
    path = os.path.realpath(path)
    new_path = _path_beside(path)
    kind = '' if isinstance(content, str) else 'b'
    try:
        _write_beside(path, new_path, 'x' + kind, content, for_owner)
        os.replace(new_path, path)
    except OSError as e:
        if e.errno in IRREPLACEABLE_ERRORS:
            with open(path, 'w' + kind, opener=_open_for_owner if for_owner else None) as fle:  # if this fails, the new file still has it
                fle.write(content)
        with contextlib.suppress(OSError):
            os.remove(new_path)
        if e.errno not in IRREPLACEABLE_ERRORS:
            raise


def put_in_place(new_path: Union[str, os.PathLike], path: Union[str, os.PathLike]) -> None:
    """
    Puts a complete file in the place of another one, with the rights of that one. The disk has all of the new file before the
    old one goes, so that a power cut leaves one of them.

    :param new_path: The complete file, in the same folder
    :param path: The file that it replaces, if there is one
    :raises OSError: the old file is still there
    """
    with open(new_path, 'r+b') as fle:  # Windows waits only for a file that may be written
        os.fsync(fle.fileno())
    if os.path.exists(path):
        shutil.copymode(path, new_path)
    os.replace(new_path, path)


def _path_beside(path):
    """A name that no other file has. It does not end as that of the file, so that nothing loads what a killed server left."""
    folder, name = os.path.split(path)
    unique = secrets.token_hex(4)
    room = MAX_NAME_BYTES - len(NEW_FILE_NAME % ('', unique))
    return os.path.join(folder, NEW_FILE_NAME % (os.fsencode(name)[:room].decode(errors='ignore'), unique))


def _open_for_owner(path, flags):
    """Opener for open() that gives a new file rights for its owner only. Takes path and flags, returns the file descriptor."""
    return os.open(path, flags, mode=0o600)


def _write_beside(path, new_path, mode, content, for_owner):
    """Write the content to a new file beside another one. If that one exists, the new file gets its owner and its access rights.

    :param path: file that the new one is going to replace; it need not exist
    :param new_path: the new file; there must be none with this name
    :param mode: mode for open(): x for text, xb for bytes
    :param content: all of the new content
    :param for_owner: whether only the owner of the folder can read the new file if path does not exist
    :raises OSError: path may not be written, or the new file could not be made or given to the owner
    """
    exists = os.path.exists(path)
    if exists and not os.access(path, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
    with open(new_path, mode, opener=_open_for_owner if exists or for_owner else None) as fle:
        fle.write(content)
        if exists or for_owner:  # any other new file replaces nothing yet: put_in_place waits when it does
            fle.flush()
            os.fsync(fle.fileno())
    if exists:
        _copy_owner_and_rights(path, new_path)
    elif for_owner:
        _give_to_owner_of_folder(new_path)


def _give_to_owner_of_folder(new_path):
    """After a first start as root, with sudo or in a container, the owner of the folder can start the server too."""
    folder, new = os.stat(os.path.dirname(new_path)), os.stat(new_path)
    if folder.st_uid != new.st_uid:
        with contextlib.suppress(OSError):  # only root can give a file away; it stays with the user who made it
            os.chown(new_path, folder.st_uid, folder.st_gid, follow_symlinks=False)


def _copy_owner_and_rights(path, new_path):
    """Give the file at new_path the owner, the access rights and the other attributes of the one at path, but the present time as its last change.

    :raises OSError: the server may not give the file to that owner
    """
    old, new = os.stat(path), os.stat(new_path)
    if (old.st_uid, old.st_gid) != (new.st_uid, new.st_gid):
        os.chown(new_path, old.st_uid, old.st_gid)
    shutil.copystat(path, new_path)  # on Linux with the access control list
    os.utime(new_path)  # copystat also copies the time of the last change


def ensure_local_config():
    """
    Checks if a local.yml config file exists. If not, generates a new local.yml file using secure random values.
    """
    local_conf_path = pathlib.Path(LOCAL_CONF_PATH)
    if local_conf_path.exists():
        return

    logging.info('Creating new secure config in %s' % local_conf_path)
    write_config_file(LOCAL_CONF_PATH, yaml.safe_dump(make_secure_config(), default_flow_style=False))
