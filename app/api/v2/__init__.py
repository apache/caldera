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

from aiohttp import web

from app.utility.plugin_routes import PluginApiRoutes

DEFAULT_UPLOAD_MAX_SIZE_MB = 25

# Request body limit, in bytes, for the routes of a sub-application.
CLIENT_MAX_SIZE = web.AppKey('client_max_size', int)


@web.middleware
async def request_size_middleware(request, handler):
    """Apply the request body limit of the sub-application that serves the route.

    aiohttp creates every request with the root application's client_max_size, so a
    limit given to a sub-application has no effect on its own. Install this on the
    root application ahead of any middleware that reads the request body.
    """
    for app in reversed(request.match_info.apps):
        limit = app.get(CLIENT_MAX_SIZE)
        if limit:
            if limit != request.client_max_size:
                request = request.clone(client_max_size=limit)
            break
    return await handler(request)


def make_app(services, upload_max_size_mb=DEFAULT_UPLOAD_MAX_SIZE_MB):
    """Build the application that serves everything below `/api/v2`, the routes of plugins included. server.py puts it into the server.

    :param services: the services of the server by name
    :param upload_max_size_mb: largest body of a request in MB; without a whole number above 0 it is DEFAULT_UPLOAD_MAX_SIZE_MB
    :return: the application, which asks for a login and answers unreadable JSON with a 400
    """
    from .responses import json_request_validation_middleware
    from .security import authentication_required_middleware_factory, pass_option_middleware

    try:
        max_size = int(upload_max_size_mb)
        max_size = max_size if max_size > 0 else DEFAULT_UPLOAD_MAX_SIZE_MB
    except (TypeError, ValueError):
        max_size = DEFAULT_UPLOAD_MAX_SIZE_MB

    app = web.Application(
        client_max_size=max_size * 1024 * 1024,
        middlewares=[
            pass_option_middleware,
            authentication_required_middleware_factory(services['auth_svc']),
            json_request_validation_middleware
        ]
    )
    app[CLIENT_MAX_SIZE] = max_size * 1024 * 1024

    from .handlers.health_api import HealthApi
    HealthApi(services).add_routes(app)

    from .handlers.config_api import ConfigApi
    ConfigApi(services).add_routes(app)

    from .handlers.planner_api import PlannerApi
    PlannerApi(services).add_routes(app)

    from .handlers.ability_api import AbilityApi
    AbilityApi(services).add_routes(app)

    from .handlers.plugins_api import PluginApi
    PluginApi(services).add_routes(app)

    from .handlers.fact_source_api import FactSourceApi
    FactSourceApi(services).add_routes(app)

    from .handlers.objective_api import ObjectiveApi
    ObjectiveApi(services).add_routes(app)

    from .handlers.adversary_api import AdversaryApi
    AdversaryApi(services).add_routes(app)

    from .handlers.agent_api import AgentApi
    AgentApi(services).add_routes(app)

    from .handlers.schedule_api import ScheduleApi
    ScheduleApi(services).add_routes(app)

    from .handlers.operation_api import OperationApi
    OperationApi(services).add_routes(app)

    from .handlers.changes_api import ChangesApi
    ChangesApi(services).add_routes(app)

    from .handlers.obfuscator_api import ObfuscatorApi
    ObfuscatorApi(services).add_routes(app)

    from .handlers.fact_api import FactApi
    FactApi(services).add_routes(app)

    from .handlers.contact_api import ContactApi
    ContactApi(services).add_routes(app)

    from .handlers.payload_api import PayloadApi
    PayloadApi(services).add_routes(app)

    from .handlers.exfil_api import ExfilApi
    ExfilApi(services).add_routes(app)

    app.router.register_resource(PluginApiRoutes('/plugins', services['app_svc']))

    return app
