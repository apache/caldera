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

import contextlib
import logging
import os
import pathlib
import secrets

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
To modify these values, edit the {{ config_path }} file and restart Caldera.
""")
LOCAL_CONF_PATH = 'conf/local.yml'
SECRET_OPTIONS = ('api_key_blue', 'api_key_red', 'app.contact.ftp.pword', 'app.contact.tunnel.ssh.user_password',
                  'crypt_salt', 'encryption_key')
HASHED_OPTIONS = ('api_key_blue', 'api_key_red')
# the passwords and tokens of the contacts: no API answer shows them, and they are changed in the config file only
CONTACT_SECRETS = ('app.contact.ftp.pword', 'app.contact.gist', 'app.contact.slack.api_key',
                   'app.contact.tunnel.ssh.host_key_passphrase', 'app.contact.tunnel.ssh.user_password')


def _is_hashed(val):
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


def hash_config_creds(config):
    """
    Hashes the red/blue API keys and any user passwords in the config dictionary.
    Modifies the configuration dictionary parameter.
    Returns True if any values were modified (hashed), False otherwise.
    """
    ph = PasswordHasher()
    any_hashed = False
    for option in HASHED_OPTIONS:
        val = config.get(option, '')

        # Skip any values that are already hashed
        if val and not _is_hashed(val):
            config[option] = ph.hash(val)
            any_hashed = True

    # Hash credentials
    for group_name, group_dict in config.get('users', dict()).items():
        for username, val in group_dict.items():
            if not _is_hashed(val):
                config['users'][group_name][username] = ph.hash(val)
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


def write_config_file(path, content):
    """
    Writes the text of a settings file whole or not at all: beside the file first, then in its place.
    """
    new_path = os.path.join(os.path.dirname(path), 'new_' + os.path.basename(path))
    try:
        with open(new_path, 'w') as fle:
            fle.write(content)
            fle.flush()
            os.fsync(fle.fileno())
        os.replace(new_path, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(new_path)
        raise


def ensure_local_config():
    """
    Checks if a local.yml config file exists. If not, generates a new local.yml file using secure random values.
    """
    local_conf_path = pathlib.Path(LOCAL_CONF_PATH)
    if local_conf_path.exists():
        return

    logging.info('Creating new secure config in %s' % local_conf_path)
    write_config_file(LOCAL_CONF_PATH, yaml.safe_dump(make_secure_config(), default_flow_style=False))
