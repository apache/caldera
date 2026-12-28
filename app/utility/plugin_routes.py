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
import logging
from urllib.parse import unquote

from aiohttp import web

from app.utility.time_limit import TimeLimitExceeded, run_with_limit


class PluginRoutes(web.AbstractResource):
    """The routes of the enabled plugins.

    aiohttp freezes the root router when the server starts. This resource is registered on it once, before that, and
    looks requests up in a router of its own, which is replaced as a whole whenever a plugin is turned on, off or
    reloaded. Each plugin has its own web.Application, so its routes, middlewares and signals leave with it.
    """

    canonical = '/'

    def __init__(self, drain_timeout=5):
        """Start without routes. drain_timeout is the number of seconds that requests and shutdown handlers of old routes get to end."""
        super().__init__()
        self.log = logging.getLogger('plugin_routes')
        self.drain_timeout = drain_timeout
        self._apps = {}  # plugin name -> application
        self._requests = {}  # application -> tasks that are still answering a request
        self._router, self._owners = self._index({})

    def application(self, name: str):
        """The application that serves plugin `name`, or None."""
        return self._apps.get(name)

    async def swap(self, name: str, app: web.Application = None) -> int:
        """Serve `app` as the routes of plugin `name` (None: serve nothing), then end what was served before.

        Nothing changes when `app` does not start or cannot be indexed. Returns the number of requests and shutdown
        handlers of the old routes that did not end; when it is not 0, old code still runs and only a restart
        removes it. With no `app` the routes are gone before this first waits.
        """
        if app is not None:
            try:
                await web.AppRunner(app).setup()
                self._index({**self._apps, name: app})
            except BaseException:  # a cancelled start must be cleaned up too
                await app.cleanup()
                raise
            self._requests[app] = set()
        old = self._apps.get(name)
        apps = {n: a for n, a in {**self._apps, name: app}.items() if a is not None}
        self._router, self._owners = self._index(apps)  # new requests see the change from here on
        self._apps = apps
        return await self._end(old) if old is not None else 0

    async def resolve(self, request):
        """Find the route of an enabled plugin for a request. aiohttp calls this. The request counts as open until it is answered.

        :param request: the request
        :return: the match and an empty set, or None and the methods that the address allows
        """
        return self._take(request, await self._router.resolve(request))

    async def resolve_of(self, name: str, request: web.Request) -> tuple:
        """Like resolve(), but only among the routes of plugin `name`."""
        app = self._apps.get(name)
        return (None, set()) if app is None else self._take(request, await app.router.resolve(request), app)

    def _take(self, request, match, app=None):
        """Pass on what a router has found for a request, and note that the application is answering it until its task ends.

        :param request: request that was looked up
        :param match: what the router returned for it
        :param app: application whose router it was; None for the common router of all plugins
        :return: match and an empty set, or None and the methods that the address allows if there is no route
        """
        if match.http_exception is not None:
            return None, getattr(match.http_exception, 'allowed_methods', set())
        if app is None:
            app = self._owners[match.route.resource]
        match.add_app(app)
        task = asyncio.current_task()
        self._requests[app].add(task)
        task.add_done_callback(self._requests[app].discard)
        return match, set()

    @staticmethod
    def _index(apps):
        """Build one router for the resources of all apps. Returns it with a mapping of each resource to its application."""
        router, owners = web.UrlDispatcher(), {}
        for app in apps.values():
            for resource in app.router.resources():
                router.register_resource(resource)
                owners.update((route.resource, app) for route in resource)
        return router, owners

    async def _end(self, app):
        """End an application whose routes are gone. Its requests get drain_timeout seconds, and as long again after they are cancelled.

        :param app: web.Application of a plugin
        :return: number of requests and shutdown handlers that are still running
        """
        stuck = await self._run(app.shutdown)  # the plugin closes its own websockets here
        left = self._requests[app] - {asyncio.current_task()}
        if left:
            _, left = await asyncio.wait(left, timeout=self.drain_timeout)
            for task in left:
                task.cancel()
        if left:
            _, left = await asyncio.wait(left, timeout=self.drain_timeout)
        stuck += await self._run(app.cleanup)
        self._requests.pop(app)
        return len(left) + stuck

    async def _run(self, signal):
        """Run a signal of an application, its shutdown or cleanup, with a time limit. An error in it is logged.

        :param signal: coroutine function that sends the signal
        :return: 1 if it is still running after it was cancelled, else 0
        """
        try:
            await run_with_limit(signal, self.drain_timeout, self.drain_timeout)
        except TimeLimitExceeded as e:
            self.log.error('A shutdown handler of a plugin did not end in time')
            return 0 if e.task.done() else 1
        except Exception:
            self.log.exception('Error while ending the routes of a plugin')
        return 0

    def __iter__(self):
        """Go through the routes of all enabled plugins; aiohttp lists them with the routes of core."""
        return iter(self._router.routes())

    def __len__(self):
        """Number of routes of all enabled plugins."""
        return len(self._router.routes())

    def get_info(self):
        """Describe this resource to aiohttp: an empty dictionary, because it has no address of its own."""
        return {}

    def raw_match(self, path):
        """Tell aiohttp that no other route can join this resource, whatever its path is."""
        return False

    def add_prefix(self, prefix):
        """Refuse to be moved below a prefix, because these routes belong on the root router.

        :param prefix: not used
        :raises RuntimeError: always
        """
        raise RuntimeError('Plugin routes belong on the root router')

    def url_for(self, **kwargs):
        """Refuse to build an address, because these routes have many.

        :param kwargs: not used
        :raises RuntimeError: always
        """
        raise RuntimeError('Plugin routes have no single address')


class PluginApiRoutes(web.AbstractResource):
    """The place of the enabled plugins in the API of core: '<address of this resource>/<name of the plugin>/...'.

    A plugin adds a route with such an address to its application like any other route. A request finds it here only
    under the name of the plugin that has added it, and only if core has no route for the request, so register this
    after the routes of core. As a part of the API it gets what every route of the API gets, such as the login check.
    """

    def __init__(self, path: str, app_svc):
        """Take the address of this resource as path, and the app service as app_svc, whose plugin_routes has the routes of the plugins."""
        super().__init__()
        self._path = path
        self._app_svc = app_svc

    @property
    def canonical(self):
        """Address of this resource, with the prefix of the API in front of it once aiohttp has added that."""
        return self._path

    async def resolve(self, request):
        """Find the route for a request among those of the plugin that the address names. aiohttp calls this.

        :param request: the request
        :return: the match and an empty set, or None and the methods that the address allows
        """
        name, below, _ = request.rel_url.path_safe.removeprefix(self._path + '/').partition('/')
        return await self._app_svc.plugin_routes.resolve_of(unquote(name), request) if below else (None, set())

    def __iter__(self):
        """List no routes here."""
        return iter(())  # they are listed on the root router, with all routes of the plugins

    def __len__(self):
        """Always 0, as __iter__ lists no routes."""
        return 0

    def get_info(self):
        """Describe this resource to aiohttp: an empty dictionary."""
        return {}

    def raw_match(self, path):
        """Tell aiohttp that no other route can join this resource, whatever its path is."""
        return False

    def add_prefix(self, prefix):  # aiohttp says here where the API is
        """Put a prefix in front of the address. aiohttp calls this when the API is added to the root application.

        :param prefix: address of the API, such as /api/v2
        """
        self._path = prefix + self._path

    def url_for(self, **kwargs):
        """Refuse to build an address, because the routes below this resource have many.

        :param kwargs: not used
        :raises RuntimeError: always
        """
        raise RuntimeError('Plugin routes have no single address')
