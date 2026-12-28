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

import builtins
import copy
import logging
import pathlib
import secrets
import sys
import yaml

from unittest import mock

import pytest
from argon2 import PasswordHasher
from rich.console import Console
from rich.logging import RichHandler

from app.utility.config_util import ADDED_AGENT_SETTINGS, AGENT_NAMES, HASHED_OPTIONS, SECRET_OPTIONS
from app.utility.config_util import add_new_agent_settings, hash_config_creds, verify_hash, ensure_local_config, make_secure_config, select_ability_ids, \
    warn_about_agent_names


NON_SENSITIVE_CONF = {
    'app.contact.http': '0.0.0.0',
    'plugins': ['sandcat', 'stockpile'],
}
SENSITIVE_CONF = {
    'app.contact.http': '0.0.0.0',
    'plugins': ['sandcat', 'stockpile'],
    'api_key_blue': 'testapikeyblue',
    'api_key_red': 'testapikeyred',
    'users': {
        'group1': {
            'user1': 'testpassword1'
        },
        'group2': {
            'user2': 'testpassword2'
        },
    }
}

# These stand for a key the user gets elsewhere; a made-up value would look like a real one.
PLACEHOLDERS = {'app.contact.gist', 'app.contact.slack.api_key', 'app.contact.tunnel.ssh.host_key_passphrase'}


class TestConfigUtil:

    def test_verify_hash(self):
        hash_val = '$argon2id$v=19$m=65536,t=3,p=4$87lgOXDGx/9JUHuCsxlaZw$bcJp3dQcqMiYdZOCm8LLJ8ncaEwjoS1xVcPHUGs/ajU'
        plaintext = 'testpassword'
        assert verify_hash(hash_val, plaintext)
        assert not verify_hash(hash_val, 'testpassword2')
        assert not verify_hash('$argon2id$v=19$m=65536,t=3,p=4$K/WRrQC6CaEkiDF+KhKfMQ$y4dB2W/sqiCcyJX3SYPYhHenEmLv4xDuKV38Ca9FrGc', plaintext)
        assert not verify_hash('notahash', plaintext)
        assert not verify_hash('$argon2id$v=19$m=65536,t=2,p=4$87lgOXDGx/9JUHuCsxlaZw$bcJp3dQcqMiYdZOCm8LLJ8ncaEwjoS1xVcPHUGs/ajU', plaintext)
        assert not verify_hash('$argon2$v=19$m=65536,t=3,p=4$87lgOXDGx/9JUHuCsxlaZw$bcJp3dQcqMiYdZOCm8LLJ8ncaEwjoS1xVcPHUGs/ajU', plaintext)
        assert not verify_hash('$argon2idasdkl$v=19$m=65536,t=2,p=4$87lgOXDGx/laksdj$bcJp3dQcqMiYdZOCm8LLJ8ncaEwjoS1xVcPHUGs/ajU', plaintext)
        assert not verify_hash(None, plaintext)
        assert not verify_hash(hash_val, None)

    def test_hash_config_creds(self):
        config = copy.deepcopy(NON_SENSITIVE_CONF)
        assert not hash_config_creds(config)
        assert config == NON_SENSITIVE_CONF

        config = copy.deepcopy(SENSITIVE_CONF)
        assert hash_config_creds(config)
        assert SENSITIVE_CONF != config
        assert verify_hash(config['api_key_blue'], 'testapikeyblue')
        assert verify_hash(config['api_key_red'], 'testapikeyred')
        assert verify_hash(config['users']['group1']['user1'], 'testpassword1')
        assert verify_hash(config['users']['group2']['user2'], 'testpassword2')

    @pytest.mark.parametrize('value', [None, '', 12345678])
    def test_only_a_text_is_hashed(self, value):
        """Any other password stays as it is and fits nothing, and so does a list of users that is empty."""
        config = dict(api_key_red=value, users=dict(red=dict(one=value, two='testpassword2'), blue=None))
        assert hash_config_creds(config)
        assert config['api_key_red'] == config['users']['red']['one'] == value
        assert not verify_hash(value, str(value))
        assert verify_hash(config['users']['red']['two'], 'testpassword2')
        assert not hash_config_creds(dict(users=None))

    @mock.patch.object(PasswordHasher, 'hash', return_value='mockhash')
    @mock.patch.object(secrets, 'token_urlsafe', return_value='mocksecret')
    def test_ensure_local_config(self, mock_token_urlsafe, mock_hash, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        pathlib.Path('conf').mkdir()
        pathlib.Path('conf/default.yml').write_text(yaml.safe_dump(SENSITIVE_CONF))
        local = pathlib.Path('conf/local.yml')
        ensure_local_config()
        assert yaml.safe_load(local.read_text()) == {
            'app.contact.http': '0.0.0.0',
            'plugins': ['sandcat', 'stockpile'],
            'api_key_blue': 'mockhash',
            'api_key_red': 'mockhash',
            'app.contact.ftp.pword': 'mocksecret',
            'app.contact.tunnel.ssh.user_password': 'mocksecret',
            'crypt_salt': 'mocksecret',
            'encryption_key': 'mocksecret',
            'users': {
                'red': {
                    'red': 'mockhash',
                },
                'blue': {
                    'blue': 'mockhash',
                },
            }
        }
        local.write_text('my settings')
        ensure_local_config()
        assert local.read_text() == 'my settings'

    def test_a_first_start_that_ends_early_leaves_no_settings(self, tmp_path, monkeypatch):
        """It ends while the credentials are hashed, after they were shown. The next start makes new settings."""
        monkeypatch.chdir(tmp_path)
        pathlib.Path('conf').mkdir()
        pathlib.Path('conf/default.yml').write_text(yaml.safe_dump(SENSITIVE_CONF))
        with mock.patch.object(PasswordHasher, 'hash', side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
            ensure_local_config()
        assert [path.name for path in pathlib.Path('conf').iterdir()] == ['default.yml']

    @mock.patch.object(yaml, 'safe_load', return_value={'app.contact.http': '0.0.0.0', 'plugins': ['sandcat']})
    def test_make_secure_config_shows_plaintext_then_hashes(self, mock_safe_load, capsys, monkeypatch):
        generated = []
        token_urlsafe = secrets.token_urlsafe
        monkeypatch.setattr(secrets, 'token_urlsafe', lambda: generated.append(token_urlsafe()) or generated[-1])
        # The log handler of server.py, in a window of 80 columns
        handler = RichHandler(markup=False, console=Console(file=sys.stdout, width=80))
        monkeypatch.setattr(logging.root, 'handlers', [handler])
        monkeypatch.setattr(logging.root, 'level', logging.INFO)

        with mock.patch.object(builtins, 'open', mock.mock_open()):
            config = make_secure_config()

        # The admin can read and copy every credential: each value is on one line
        shown = capsys.readouterr().out
        internal = [config[name] for name in SECRET_OPTIONS if name not in HASHED_OPTIONS]
        assert len(generated) > len(internal)
        assert [value for value in generated if value not in internal and value not in shown] == []

        # The returned config must store argon2 hashes, not the plaintext secret
        assert config['api_key_blue'].startswith('$argon2id$'), (
            "api_key_blue should be an argon2 hash after make_secure_config, got: %r" % config['api_key_blue']
        )
        assert config['api_key_red'].startswith('$argon2id$'), (
            "api_key_red should be an argon2 hash after make_secure_config, got: %r" % config['api_key_red']
        )

    def test_first_start_makes_every_secret_that_works_as_shipped(self, monkeypatch, shipped_secrets):
        monkeypatch.chdir(pathlib.Path(__file__).parents[2])
        first, second = make_secure_config(), make_secure_config()

        made = set(shipped_secrets) - PLACEHOLDERS
        assert {'api_key_red', 'encryption_key', 'app.contact.ftp.pword'} <= made
        assert not {name for name in made if first[name] in (shipped_secrets[name], second[name])}
        assert {name: first[name] for name in PLACEHOLDERS} == {name: shipped_secrets[name] for name in PLACEHOLDERS}

    def test_select_ability_ids(self):
        abilities = [mock.Mock(ability_id=name, access=name) for name in ('red', 'blue', 'shared')]
        user = dict(access=('red', 'shared'))
        assert select_ability_ids(['shared', 'red', 'blue', 'none'], [], abilities, user) == ['shared', 'red']
        assert select_ability_ids(['red'], ['blue', 'shared', 'none'], abilities, user) == ['red', 'blue']
        assert select_ability_ids(['blue', 'red', 'blue'], ['red', 'blue'], abilities, user) == ['blue', 'red']
        assert select_ability_ids(['blue', 'none'], ['red'], abilities, None) == ['blue']

    def test_only_a_missing_setting_for_agents_is_added(self):
        """A value that is there stays, whatever it is. Something else than settings stays too."""
        own = dict.fromkeys(ADDED_AGENT_SETTINGS, 'own')
        for config in ({**own, 'sleep_min': 5}, dict.fromkeys(ADDED_AGENT_SETTINGS), dict.fromkeys(ADDED_AGENT_SETTINGS, ''), ['x'], 'x', None):
            assert add_new_agent_settings(config) == config
        assert add_new_agent_settings(dict(sleep_min=5)) == {**ADDED_AGENT_SETTINGS, 'sleep_min': 5}

    @pytest.mark.parametrize('name', AGENT_NAMES)
    def test_an_agent_name_that_is_not_plain_is_named_in_the_log(self, caplog, name):
        plain = dict.fromkeys(AGENT_NAMES, 'splunkd')
        for value in ('', 'my agent', '.', '-a', 'a' * 129, 'ä', 'a\nb', 'a/b', '$(a)', 386, 1.5, True, None, [], ['splunkd'], {}):
            config = {**plain, name: value}
            caplog.clear()
            warn_about_agent_names(config)
            assert [[other in line for other in AGENT_NAMES] for line in caplog.messages] == [[other == name for other in AGENT_NAMES]], value
            assert config == {**plain, name: value}

    def test_every_other_file_for_agents_gives_no_warning(self, caplog):
        for config in (dict.fromkeys(AGENT_NAMES, 'a-B_1.c'), dict(sleep_min='a b'), {}, None, [*AGENT_NAMES], ' '.join(AGENT_NAMES), 5):
            warn_about_agent_names(config)
        assert caplog.messages == []
