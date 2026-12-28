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

from collections import namedtuple
from functools import partial
import hmac
from importlib import import_module
import json
import os
import time
from urllib.parse import urlsplit

from aiohttp import web, web_request
from aiohttp.web_exceptions import HTTPUnauthorized, HTTPForbidden
from aiohttp_security import api as aiohttp_security_api
from aiohttp_security import SessionIdentityPolicy, check_permission, remember, forget
from aiohttp_security import setup as setup_security
from aiohttp_security.abc import AbstractAuthorizationPolicy
from aiohttp_session import SESSION_KEY, get_session, setup as setup_session
from aiohttp_session.cookie_storage import EncryptedCookieStorage

from app.service.interfaces.i_auth_svc import AuthServiceInterface
from app.service.interfaces.i_login_handler import LoginHandlerInterface
from app.service.login_handlers.default import DefaultLoginHandler
from app.utility.base_service import BaseService
from app.utility.config_util import HashChecker, each_user, verify_hash


HEADER_API_KEY = 'KEY'
COOKIE_SESSION = 'API_SESSION'
COOKIE_PATH = os.path.join('data', 'cookie_storage')
DEFAULT_SESSION_DAYS = 7  # as in conf/default.yml
CONFIG_API_KEY_RED = 'api_key_red'
CONFIG_API_KEY_BLUE = 'api_key_blue'
CONFIG_AUTH_LOGIN_HANDLER = 'auth.login.handler.module'
METHODS_THAT_READ = ('GET', 'HEAD', 'OPTIONS')
LOGIN_PAGE = 'login_page'  # in a session: the `Origin` of the login
FROM_OWN_PAGE = 'from_own_page'  # in a request that has a login: it was found to come from a page of this server
# Only a text: a header in which a proxy names an address is not used
NOT_FROM_OWN_PAGE = dict(error='The request does not come from a page of this server', details=dict(reasons=[
    'When Caldera is behind a proxy, set the proxy to pass on the `Host` header of the browser unchanged, port included',
    'Log in again on the page that you use']))
LOGOUT_SECONDS = 60  # for which a logout is remembered: a request that waits looks much more often


def for_all_public_methods(decorator):
    """Class decorator that puts ``decorator`` on every public method of the class.

    Private methods, properties and inherited methods are left alone, so a method a class inherits is only guarded
    if the parent class is decorated as well.
    """
    return partial(_decorate_public_methods, decorator)


def _decorate_public_methods(decorator, cls):
    """Replace each public method that cls itself defines with decorator(method), and return cls. See for_all_public_methods."""
    own_public = {name: getattr(cls, name) for name in vars(cls) if not name.startswith('_')}
    for name, member in own_public.items():
        if callable(member):
            setattr(cls, name, decorator(member))
    return cls


def check_authorization(func):
    """Decorator that lets a web request reach the coroutine method ``func`` only if its caller may use Caldera.

    The class needs the authentication service in ``self.auth_svc``. That service checks the request, which is the
    first argument after ``self``, and raises the response for a refused one, so ``func`` does not run. A call that
    does not pass an aiohttp request there comes from other code in the server and is not checked.
    """
    async def guarded(*args, **kwargs):
        """Check the request, if args has one right after self, then call func with args and kwargs and return its result.

        A refused request raises the response of the authentication service, and func does not run.
        """
        if len(args) > 1 and type(args[1]) is web_request.Request:
            await args[0].auth_svc.check_permissions('app', args[1])
        return await func(*args, **kwargs)

    return guarded


def is_address_of_server(address: str, request: web.Request) -> bool:
    """True if a web address has the host and port that this request was sent to."""
    try:
        host = urlsplit(address).netloc.lower()
    except ValueError:  # not an address
        return False
    return bool(host) and host == request.host.lower()


class AuthService(AuthServiceInterface, BaseService):
    """Knows who may use the server: its users, their sessions, the API keys and the login handler. The web handlers ask it about each request."""

    User = namedtuple('User', ['username', 'password', 'permissions'])

    def __init__(self):
        """Start without users and login handlers; apply() and set_login_handlers() add them. Registers itself as auth_svc."""
        self.user_map = dict()
        self.log = self.add_service('auth_svc', self)
        self._login_handler = None
        self._default_login_handler = None
        self._hash_checker = HashChecker()
        self.ui_dev_address = None  # of the web pages that `--uidev` serves
        self._digest_key = os.urandom(32)
        self._known_api_keys = dict()  # name of the setting -> (its hash, a digest of the key that was found to fit it)
        self._logouts = dict()  # a digest of the login -> the time until which its logout is remembered

    @property
    def default_login_handler(self):
        return self._default_login_handler

    async def apply(self, app, users):
        """Create the users and set up the login sessions of the web server. The server calls this once, at its start.

        :param app: the web application that gets the users and the sessions
        :param users: the setting `users`: for each group a dict of user names and passwords
        """
        for group, username, password in each_user(users):
            await self.create_user(username, password, group)
        app.user_map = self.user_map
        max_age = self._session_seconds(self.get_config('session_expiration_days'))
        secret_key = self._login_key_for(users)

        # Pass max_age to the storage initializer. Lax, not Strict: a link on another page opens Caldera signed in.
        storage = EncryptedCookieStorage(secret_key, cookie_name=COOKIE_SESSION, max_age=max_age, samesite='Lax')
        setup_session(app, storage)
        policy = LoginPolicy()
        setup_security(app, policy, DictionaryAuthorizationPolicy(self.user_map))

    @staticmethod
    def _session_seconds(days):
        """How long a login lasts. Without a usable number of days, as in the settings of an older version, it is the
        default."""
        try:
            seconds = int(float(days) * 86400)
        except (ValueError, TypeError, OverflowError):
            seconds = 0
        return seconds if seconds > 0 else DEFAULT_SESSION_DAYS * 86400

    def _login_key_for(self, users):
        """The key that protects the logins with these users and passwords. It is another one when they change, so that a
        login from before the change is no longer valid."""
        credentials = repr(sorted(repr(user) for user in each_user(users)))
        return hmac.digest(self._load_login_key(), credentials.encode(), 'sha256')

    def _load_login_key(self):
        """The key that protects the logins. It is kept in data/cookie_storage, so that they outlast a restart. A key
        that cannot be read is replaced by a new one."""
        file_svc = self.get_service('file_svc')
        if os.path.exists(COOKIE_PATH):
            try:
                secret_key = file_svc._read(COOKIE_PATH)
                if len(secret_key) == 32:
                    return secret_key
                problem = 'it is not 32 bytes long'
            except Exception as e:
                problem = repr(e)
            self.log.warning('A new %s was made, because the old one could not be read: %s. Everybody has to log in again. '
                             'Nothing else is lost, and --fresh is not needed for this.', COOKIE_PATH, problem)
        secret_key = os.urandom(32)
        try:
            file_svc._save(COOKIE_PATH, secret_key, encrypt=True)
        except Exception as e:
            self.log.warning('Could not save %s, so all logins end when the server stops: %s', COOKIE_PATH, e)
        return secret_key

    async def create_user(self, username, password, group):
        """Adds the user with the permissions (group, 'app'). A group that names the APP access, in any letter case,
        gives ('app',), so each access value is held once."""
        permissions = ('app',) if str(group).lower() == 'app' else (group, 'app')
        self.user_map[username] = self.User(username, password, permissions)

    async def logout_user(self, request):
        """End the login that request has. A logout is remembered for LOGOUT_SECONDS, so that another request that still waits learns of it.

        :param request: the request of the user
        :raises web.HTTPFound: always, it leads to the start page
        """
        if await self.request_has_valid_user_session(request):
            now = time.monotonic()
            self._logouts = {login: end for login, end in self._logouts.items() if end > now}
            self._logouts[self._get_login_digest(request)] = now + LOGOUT_SECONDS
        await forget(request, web.Response())
        raise web.HTTPFound('/')

    async def login_user(self, request):
        """Log a user in and save the session

        The configured login handler decides every login. If a custom (non-default) login handler fails
        with an unexpected exception, the login is refused: the request is not passed to the default login
        handler, any identity the failing handler stored in the session is dropped, and the response is
        HTTP 503 (Service Unavailable).

        :param request:
        :raises web.HTTPRedirection: the HTTP response/location of where the user is trying to navigate
        :raises web.HTTPUnauthorized: HTTP unauthorized response as provided by the login handler.
        :raises web.HTTPForbidden: HTTP forbidden response as provided by the login handler.
        :raises web.HTTPSuccessful: HTTP successful response as provided by the login handler.
        :raises web.HTTPServiceUnavailable: too many logins are waiting, or a custom login handler failed with an
            unexpected exception.
        :raises web.HTTPUnsupportedMediaType: the form names a charset that core does not read.
        """
        try:
            self.log.debug('Using login handler "%s" for login', self._login_handler.name)
            await self._login_handler.handle_login(request)
        except (web.HTTPRedirection, web.HTTPUnauthorized, web.HTTPForbidden, web.HTTPSuccessful) as allowed_exception:
            raise allowed_exception
        except Exception as e:
            if isinstance(e, (web.HTTPServiceUnavailable, web.HTTPUnsupportedMediaType)) and isinstance(self._login_handler, DefaultLoginHandler):
                raise  # too many logins are waiting, or the form cannot be read: an answer, not a failure
            self.log.exception('Exception when handling login request.')

            if not isinstance(self._login_handler, DefaultLoginHandler):
                # Refuse the login. Do not hand it to the default login handler, and make sure the session
                # does not keep an identity the failing handler may have stored before it failed.
                self.log.warning('Login refused because login handler "%s" failed', self._login_handler.name)
                refusal = web.HTTPServiceUnavailable()
                await forget(request, refusal)
                raise refusal
            else:
                # We ran into an unexpected exception when using the default login handler.
                raise e

    async def login_redirect(self, request, use_template=True):
        """Redirect user to login page using the configured login handler. Will fall back to the
        default login handler if an unexpected exception is raised. The fallback only shows, or redirects
        to, the default login page; it never signs anyone in, and the login itself is still decided by the
        configured login handler (see login_user).

        :param request:
        :param use_template: Determines if the login handler should return an html template rather than raise
            an HTTP redirect, if applicable. Defaults to True. The default login handler then needs a plugin with
            a template login.html, because core has none; without one, set this to False.
        :type use_template: bool, optional
        """
        try:
            self.log.debug('Using login handler "%s" for login redirect', self._login_handler.name)
            return await self._login_handler.handle_login_redirect(request, use_template=use_template)
        except (web.HTTPRedirection, web.HTTPUnauthorized, web.HTTPForbidden, web.HTTPSuccessful) as allowed_exception:
            raise allowed_exception
        except Exception as e:
            self.log.exception('Exception when handling login redirect.')

            # Fallback if not already using default login handler
            if not isinstance(self._login_handler, DefaultLoginHandler):
                self.log.debug('Falling back to default login handler')
                return await self._default_login_handler.handle_login_redirect(request, use_template=use_template)
            else:
                # We ran into an unexpected exception when using the default login handler.
                raise e

    def request_has_valid_api_key(self, request):
        """For code that cannot wait: the server does nothing else while this compares the key. See _find_api_key."""
        request_api_key = request.headers.get(HEADER_API_KEY)
        if request_api_key is None:
            return False
        for i in [CONFIG_API_KEY_RED, CONFIG_API_KEY_BLUE]:
            hashed_api_key = self.get_config(i)
            if hashed_api_key is not None and verify_hash(hashed_api_key, request_api_key):
                return True
        return False

    async def _find_api_key(self, request):
        """The name of the setting that holds the API key of this request, or None if it has no valid one.

        A key that was right once is recognized by a digest of it. Digests are only kept in memory, and their key is
        another one after each start.

        :raises web.HTTPServiceUnavailable: too many requests with an unknown key are waiting
        """
        request_api_key = request.headers.get(HEADER_API_KEY)
        if not request_api_key:
            return None
        digest = hmac.digest(self._digest_key, request_api_key.encode(errors='surrogateescape'), 'sha256')
        hashes = {name: self.get_config(name) for name in (CONFIG_API_KEY_RED, CONFIG_API_KEY_BLUE)}
        for name, hashed_api_key in hashes.items():
            known_hash, known_digest = self._known_api_keys.get(name, (None, b''))
            if known_hash == hashed_api_key and hmac.compare_digest(known_digest, digest):
                return name
        if self._hash_checker.is_busy:
            raise web.HTTPServiceUnavailable()
        for name, hashed_api_key in hashes.items():
            if await self._hash_checker.verify(hashed_api_key, request_api_key):
                self._known_api_keys[name] = (hashed_api_key, digest)
                return name
        return None

    async def request_has_valid_user_session(self, request):
        return await aiohttp_security_api.authorized_userid(request) is not None

    async def handle_successful_login(self, request, username):
        self.log.debug('%s logging in', username)
        response = web.HTTPFound('/')
        await remember(request, response, username)
        raise response

    async def check_permissions(self, group, request):
        """Allow a request that has a valid API key, or a session whose user holds the permission ``group``.

        Any other request is refused: the configured login handler is asked for a login redirect, and the HTTP
        exception it raises is the response (the default login handler redirects to the login page). If the login
        handler returns instead of raising, the request is refused with the original HTTP 401 (no signed-in user)
        or HTTP 403 (the signed-in user lacks the permission), so the guarded handler never runs for a refused request.

        :param group: the permission the request needs, e.g. 'app'
        :param request:
        :return: True for a valid API key, otherwise None
        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        :raises web.HTTPForbidden: a change with a permitted session that does not come from a page of this server
        :raises web.HTTPException: the refusal for a request without a valid API key or permitted session
        """
        try:
            if await self._find_api_key(request):
                return True
            await check_permission(request, group)
        except (HTTPUnauthorized, HTTPForbidden) as refusal:
            await self.login_redirect(request, use_template=False)
            self.log.debug('Login handler "%s" returned a login redirect without raising; refusing the request',
                           self._login_handler.name)
            raise refusal
        await self._require_own_page(request)

    async def _require_own_page(self, request):
        """Refuse a change that has the login of a user and does not come from a page of this server. A request with an API key
        does not need this check."""
        if request.method in METHODS_THAT_READ:
            return
        if not await self._is_from_own_page(request):
            self.log.warning('Refused %s %.200r: it comes from %.200r, which is no page of this server', request.method, request.path,
                             request.headers.get('Origin'))
            raise web.HTTPForbidden(content_type='application/json', text=json.dumps(NOT_FROM_OWN_PAGE))
        request[FROM_OWN_PAGE] = True

    async def _is_from_own_page(self, request):
        """A browser names the address of the page in `Origin`, and compares it with the one it sends the request to in
        `Sec-Fetch-Site` (only over https or to this machine). That is right behind a proxy too, and so is the address
        that the login came from. A script sends neither."""
        origin, site = request.headers.get('Origin'), request.headers.get('Sec-Fetch-Site')
        if origin and origin != 'null' and origin in (self.ui_dev_address, (await get_session(request)).get(LOGIN_PAGE)):
            return True
        if site:
            return site in ('same-origin', 'none')
        return origin is None or is_address_of_server(origin, request)

    async def get_permissions(self, request):
        """Tell the access of the sender of a request: that of the user who is logged in, else that of the API key.

        :param request: the request, with a session or an API key
        :return: the values of Access, first that of the group; empty if the request has neither a known user nor a valid key
        :raises KeyError: the user is in a group that core does not know
        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        """
        identity_policy = request.config_dict.get(aiohttp_security_api.IDENTITY_KEY)
        identity = await identity_policy.identify(request)
        if identity in self.user_map:
            # each access value once, in the order of the user's permissions (the group's first)
            return list(dict.fromkeys(self.Access[p.upper()] for p in self.user_map[identity].permissions))
        api_key_name = await self._find_api_key(request)
        if api_key_name == CONFIG_API_KEY_RED:
            return self.Access.RED, self.Access.APP
        elif api_key_name == CONFIG_API_KEY_BLUE:
            return self.Access.BLUE, self.Access.APP
        return ()

    async def get_current_permissions(self, request: web.Request) -> tuple | list:
        """The access of a request that has waited, as it is now. It has none any more if its login has ended meanwhile, by a
        logout, by its age or because the user is gone, or if its API key has.

        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        """
        if self._get_login_digest(request) in self._logouts:
            return ()
        request.pop(SESSION_KEY, None)  # the login, as it was read when the request came
        return await self.get_permissions(request)

    def _get_login_digest(self, request):
        """Return a digest of the login cookie of the request, so that a login can be recognized without keeping the cookie. The key is new at each start."""
        return hmac.digest(self._digest_key, request.cookies.get(COOKIE_SESSION, '').encode(errors='surrogateescape'), 'sha256')

    async def get_requester(self, request: web.Request) -> tuple[str | None, str | None]:
        """Who sends a request, as (name, type): the account, or the group of the API key that was used.

        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        """
        username = await aiohttp_security_api.authorized_userid(request)
        if username:
            return username, 'account'
        groups = {CONFIG_API_KEY_RED: 'red', CONFIG_API_KEY_BLUE: 'blue'}
        api_key_name = await self._find_api_key(request)
        return (groups[api_key_name], 'api_key') if api_key_name else (None, None)

    async def is_request_authenticated(self, request):
        """True for a request with a valid API key or the session of a user.

        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        :raises web.HTTPForbidden: a change with the session of a user that does not come from a page of this server
        """
        if await self._find_api_key(request):
            return True
        if not await self.request_has_valid_user_session(request):
            return False
        await self._require_own_page(request)
        return True

    async def set_login_handlers(self, services, primary_handler=None):
        """Sets the default login handler for the auth service, as well as the custom login handler if specified in the
        primary_handler parameter or in the config file. The custom login handler will take priority for login methods
        during login_user and redirects during check_permissions.

        If no login handler was specified in the config file or via the primary_handler parameter,
        the auth service will use only the default handler.

        :param services: services used to set up the login handlers.
        :type services: dict
        :param primary_handler: Login handler for the auth service. If None, the config file will
            be used to load the primary login handler. Must implement the LoginHandlerInterface.
            Defaults to None.
        :type primary_handler: LoginHandlerInterface, optional
        :raises TypeError: The provided login handler does not implement the LoginHandlerInterface.
        """
        self._configure_default_login_handler(services)
        provided_handler = primary_handler if primary_handler else self._get_login_handler_from_config(services)
        if provided_handler:
            if isinstance(provided_handler, LoginHandlerInterface):
                self.log.debug('Setting primary login handler: %s', provided_handler.name)
                self._login_handler = provided_handler
            else:
                raise TypeError('Attempted to set login handler that does not implement LoginHandlerInterface.')
        else:
            self.log.debug('Using default login handler.')
            self._login_handler = self._default_login_handler

    def _get_login_handler_from_config(self, services):
        login_handler_module_path = self.get_config(CONFIG_AUTH_LOGIN_HANDLER)
        if login_handler_module_path and login_handler_module_path != 'default':
            self.log.debug('Fetching login handler from config from module: %s', login_handler_module_path)
            login_handler = import_module(login_handler_module_path).load_login_handler(services)
            return login_handler

    def _configure_default_login_handler(self, services):
        self._default_login_handler = DefaultLoginHandler(services)


class LoginPolicy(SessionIdentityPolicy):
    """Keeps beside the user from which page the login came: behind a proxy the server may not know its own address."""

    async def identify(self, request):
        """A login without that page has ended, so that its user logs in again."""
        return await super().identify(request) if LOGIN_PAGE in await get_session(request) else None

    async def remember(self, request, response, identity, **kwargs):
        """Remembers the user, and the page that the login came from."""
        await super().remember(request, response, identity, **kwargs)
        (await get_session(request))[LOGIN_PAGE] = request.headers.get('Origin')

    async def forget(self, request, response):
        """Take the user, and the page that the login came from, out of the session of request. The response is not changed here."""
        await super().forget(request, response)
        (await get_session(request)).pop(LOGIN_PAGE, None)


# This class and the User tuple of AuthService are adapted from demo/dictionary_auth/ in aiohttp-security 0.4.0
# (Apache License 2.0), see LICENSE.
class DictionaryAuthorizationPolicy(AbstractAuthorizationPolicy):

    def __init__(self, user_map):
        super().__init__()
        self.user_map = user_map

    async def authorized_userid(self, identity):
        """Retrieve authorized user id.
        Return the user_id of the user identified by the identity
        or 'None' if no user exists related to the identity.
        """
        if identity in self.user_map:
            return identity

    async def permits(self, identity, permission, context=None):
        """Check user permissions.
        Return True if the identity is allowed the permission in the
        current context, else return False.
        """
        user = self.user_map.get(identity)
        if not user:
            return False
        return permission in user.permissions
