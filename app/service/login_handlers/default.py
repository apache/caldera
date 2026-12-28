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

import importlib.util
import logging

from aiohttp import web
from aiohttp_jinja2 import render_template

from app.service.interfaces.i_login_handler import LoginHandlerInterface
from app.utility.config_util import HashChecker

HANDLER_NAME = 'Default Login Handler'
BUSY_MESSAGE = 'The server is busy with other logins. Try again in a moment.'
LDAP_PACKAGE_MISSING = ('LDAP login is configured, but the optional "ldap3" package is not installed. '
                        'Install it with: pip install -r requirements-ldap.txt')


class DefaultLoginHandler(LoginHandlerInterface):
    """Checks the name and password of a login form against the users of the server, or with LDAP if the setting `ldap` is there.

    AuthService uses it unless the settings name another login handler. It is also the one that shows the login page if that other one fails.
    """

    def __init__(self, services):
        """Prepare the login with the users of the configuration, or with LDAP if the main configuration has the setting `ldap`.
        The log has an error if LDAP is set up but its package is missing.

        :param services: Services of the server by name; `auth_svc` is used at each login
        """
        super().__init__(services, HANDLER_NAME)
        self.log = logging.getLogger('default_login_handler')
        self._hash_checker = HashChecker()
        self._ldap_config = self.get_config('ldap')
        if self._ldap_config and importlib.util.find_spec('ldap3') is None:
            self.log.error(LDAP_PACKAGE_MISSING)

    async def handle_login(self, request, **kwargs):
        """Handle login request

        :param request:
        :raises web.HTTPFound: the redirect to '/', after a login and also after a wrong name or password
        :raises web.HTTPServiceUnavailable: too many logins are waiting, so this one was not checked
        """
        data = await request.post()
        username = data.get('username')
        password = data.get('password')
        if username and password:
            if self._ldap_config:
                verified = await self._ldap_login(username, password)
            else:
                verified = await self._check_credentials(request.app.user_map, username, password)

            if verified:
                auth_svc = self.services.get('auth_svc')
                if not auth_svc:
                    raise Exception('Auth service not available.')
                await auth_svc.handle_successful_login(request, username)
            else:
                self.log.warning('Failed login attempt for %.100r from %s', username, request.remote)
        raise web.HTTPFound('/')

    async def handle_login_redirect(self, request, **kwargs):
        """Handle login redirect.

        Core has no template login.html. The login page of the web interface is the page '/login' of Magma.

        :return: login.html from the templates folder of a plugin, if use_template is set to True in kwargs. If no plugin has one, this fails.
        :raises web.HTTPFound: HTTPFound exception to redirect to the '/login' page if use_template
            is set to False or not included in kwargs.
        """
        if kwargs.get('use_template'):
            return render_template('login.html', request, dict())
        else:
            raise web.HTTPFound('/login')

    # Adapted from demo/dictionary_auth/authz.py in aiohttp-security 0.4.0 (Apache License 2.0), see LICENSE.
    async def _check_credentials(self, user_map, username, password):
        """Check a name and password against the users of the configuration.

        :param user_map: Users by name, each with the hash of its password
        :param username: Name from the login form
        :param password: Password from the login form, in plain text
        :return: True if the user exists and the password is right
        :raises web.HTTPServiceUnavailable: too many logins are waiting to be checked
        """
        if self._hash_checker.is_busy:  # before the user is looked up: the answer is the same for every name
            raise web.HTTPServiceUnavailable(text=BUSY_MESSAGE)
        user = user_map.get(username)
        # Every name takes as long: one without a password to compare is compared with the one of another user, and refused.
        compared = next((each for each in (user, *user_map.values()) if each and each.password and isinstance(each.password, str)), None)
        return compared is not None and await self._hash_checker.verify(compared.password, password) and compared is user

    async def _ldap_login(self, username, password):
        """Check a name and password by logging in to the LDAP server of the configuration. A user that the server does not know yet is created
        in the red or blue group, after the groups in the directory.

        :param username: Name from the login form
        :param password: Password from the login form, in plain text
        :return: True if the login is right; False also if the package or the LDAP server is missing, or the group cannot be found out
        """
        try:
            import ldap3
            from ldap3.core.exceptions import LDAPException
            from ldap3.utils.dn import escape_rdn
        except ImportError:
            self.log.error(LDAP_PACKAGE_MISSING)
            return False

        server = ldap3.Server(self._ldap_config.get('server'))
        dn = self._ldap_config.get('dn') or ''
        user_attr = self._ldap_config.get('user_attr') or 'uid'
        user_format_string = self._ldap_config.get("user_format") or "{user_attr}={user},{dn}"
        # Only a path such as cn={user},{dn} has characters to escape, not another form such as DOMAIN\{user} or {user}@domain
        is_path = '=' in user_format_string.partition('{user}')[0]
        try:
            user_string = user_format_string.format(user_attr=user_attr, user=escape_rdn(username) if is_path else username, dn=dn)
        except KeyError:
            user_string = '%s=%s,%s' % (user_attr, escape_rdn(username), dn)

        try:
            with ldap3.Connection(server, user=user_string, password=password) as conn:
                if conn.bind():
                    auth_svc = self.services.get('auth_svc')
                    if username not in auth_svc.user_map:
                        group = await self._ldap_get_group(conn, dn, username, user_attr)
                        if not group:
                            return False
                        await auth_svc.create_user(username, None, group)
                    return True
        except LDAPException:
            self.log.error('Unable to connect to LDAP server')

        return False

    async def _ldap_get_group(self, connection, dn, username, user_attr):
        """
        Get the group of a user whose password was right. A user in no group, or one that the search does not find, is blue.
        :return: 'red', 'blue', or None if the directory answers the search with an error, so that the group is not known
        """
        from ldap3.core.exceptions import LDAPAttributeError
        from ldap3.core.results import RESULT_NO_SUCH_OBJECT, RESULT_SUCCESS
        from ldap3.utils.conv import escape_filter_chars

        group_attr = self._ldap_config.get('group_attr') or 'objectClass'
        red_group_name = self._ldap_config.get('red_group') or 'red'

        try:
            connection.search(dn, '(%s=%s)' % (user_attr, escape_filter_chars(username)), attributes=[group_attr])
        except LDAPAttributeError:
            self.log.error('Invalid group_attr in config: %s', group_attr)
            return 'blue'

        if not connection.entries:
            if connection.result['result'] not in (RESULT_SUCCESS, RESULT_NO_SUCH_OBJECT):
                self.log.error('LDAP: the login of %r is refused, because the search for the group failed: %s (%s). The next login searches again.',
                               username, connection.result['description'], connection.result['result'])
                return None
            self.log.warning('LDAP: the search for the group of %r found nobody, so the group is blue. Check the settings dn and user_attr.', username)
            return 'blue'
        groups_result = connection.entries[0][group_attr].value
        if ((isinstance(groups_result, list) and red_group_name in groups_result)
                or red_group_name == groups_result):
            return 'red'
        else:
            return 'blue'
