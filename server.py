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

import argparse
import asyncio
import json
import logging
import os
import signal
from pathlib import Path
import subprocess
import sys
import traceback
import warnings

from app.utility import doctor

try:
    from rich.console import Console
    from rich.logging import RichHandler
    from rich.theme import Theme
    import aiohttp_apispec
    from aiohttp_apispec import validation_middleware
    from aiohttp import web

    import app.api.v2
    from app import version
    from app.ascii_banner import ASCII_BANNER, no_color, print_rich_banner
    from app.api.rest_api import RestApi
    from app.api.v2.responses import apispec_request_validation_middleware
    from app.api.v2.security import pass_option_middleware
    from app.objects.c_agent import Agent
    from app.objects.c_obfuscator import Obfuscator
    from app.objects.c_plugin import Plugin
    from app.objects.secondclass.c_executor import Executor
    from app.objects.secondclass.c_link import Link
    from app.service.app_svc import AppService
    from app.service.auth_svc import AuthService
    from app.service.contact_svc import ContactService
    from app.service.data_svc import DataService, DATA_BACKUP_DIR
    from app.service.knowledge_svc import KnowledgeService
    from app.service.event_svc import EventService
    from app.service.file_svc import FileDecryptionError, FileSvc
    from app.service.learning_svc import LearningService
    from app.service.planning_svc import PlanningService
    from app.service.plugin_svc import PluginService
    from app.service.rest_svc import RestService
    from app.utility.background_task import run_in_background
    from app.utility.base_object import AppConfigGlobalVariableIdentifier
    from app.utility.base_world import BaseWorld
    from app.utility.config_util import add_new_agent_settings, ensure_local_config, warn_about_agent_names, write_file
except Exception:
    old_packages = doctor.find_old_packages(Path())
    if not old_packages:
        raise
    traceback.print_exc()
    sys.exit("\n".join(f"{old.message} {old.remedy}" for old in old_packages))


MAGMA_PATH = "./plugins/magma"
TASKS_STOP_TIMEOUT = 5  # seconds that the tasks that are left get to end when the server has saved its state
COLORED = dict(markup=True)  # for a log line whose text holds its own colors


def setup_logger(level=logging.DEBUG):
    """Set up the log of the server on the console, with colors unless they are turned off. Loggers that exist by now are silenced,
    except aiohttp.server, asyncio and the warnings of markdown_it; warnings of Python go to the log as well.

    :param level: Lowest level that is shown, such as logging.INFO
    """
    format = "%(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"
    if no_color():
        logging.basicConfig(level=level, format=format, datefmt=datefmt)
    else:
        # A line can hold any text. A character that the output has no bytes for is written as its number, such as \udcff.
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="backslashreplace")
        console = Console(theme=Theme({"logging.level.warning": "yellow"}))
        # Most lines hold text that comes from somewhere else, so a square bracket in a line is no markup.
        logging.basicConfig(
            level=level,
            format=format,
            datefmt=datefmt,
            handlers=[RichHandler(rich_tracebacks=True, markup=False, console=console)]
        )

    for logger_name in logging.root.manager.loggerDict.keys():
        if logger_name in ("aiohttp.server", "asyncio"):
            continue
        else:
            logging.getLogger(logger_name).setLevel(100)
    # Its errors are the only trace of a request that failed. Without a level of its own it has the one of "aiohttp".
    logging.getLogger("aiohttp.server").setLevel(level)
    logging.getLogger("markdown_it").setLevel(logging.WARNING)
    logging.captureWarnings(True)


async def start_server():
    await auth_svc.apply(app_svc.application, BaseWorld.get_config("users"))
    runner = web.AppRunner(app_svc.application)
    await runner.setup()
    await web.TCPSite(
        runner, BaseWorld.get_config("host"), BaseWorld.get_config("port")
    ).start()


def _run_until_done(loop, task):
    """Run the task to its end after a signal has interrupted the loop, whatever this has left there. A task that was
    interrupted hands the KeyboardInterrupt on to the task that waits for it, so it can come back several times. And the
    end of an earlier task may still be about to stop the loop."""
    task.add_done_callback(lambda _: loop.stop())
    while not task.done():
        try:
            loop.run_forever()
        except (KeyboardInterrupt, SystemExit):  # a plugin may call exit() while it stops
            logging.debug("The server is stopping already.")


def run_tasks(services, run_vue_server=False):
    """Run the server until it is told to stop: load the saved state, the contacts, the plugins and their data, then listen for requests.
    SIGINT and SIGTERM stop it, and the state is saved then if it had been loaded.

    :param services: Services of the server by name
    :param run_vue_server: Whether to start the development server of the web interface too; any value that counts as true does
    :raises SystemExit: with code 1 if the saved state cannot be decrypted, or could not be saved at the end
    """
    teardown = None  # the task that stops the server and saves its state
    stopping = False  # from the KeyboardInterrupt on
    interrupted = []  # not empty from a signal until the loop goes on

    def _go_on():
        """The loop goes on after a signal: either the server is stopping, or something has dropped the KeyboardInterrupt."""
        interrupted.clear()
        if not stopping:
            raise KeyboardInterrupt

    def _handle_stop_signal(*args):
        """Convert SIGINT (Ctrl+C) and SIGTERM into KeyboardInterrupt to reuse the existing teardown path.

        When Caldera runs as a systemd service (or with ``& disown`` / ``nohup``),
        the process receives SIGTERM on shutdown rather than SIGINT/KeyboardInterrupt.
        Without this handler the teardown/save logic is never called, so operations
        and other in-memory state are lost (issue #3018).

        Python ignores what is raised while it cleans up an object, and other code may
        catch it.  So the loop raises it again, unless the server is stopping by then.

        A further signal must not end the last save. It ends what the teardown waits for at
        that time, a plugin or the contacts, and nothing else.
        """
        running = asyncio.current_task(loop)
        if teardown is None and not interrupted:
            interrupted.append(True)
            if not loop.is_closed():
                loop.call_soon_threadsafe(_go_on)
            raise KeyboardInterrupt
        if teardown and not teardown.done() and running is not teardown:
            loop.call_soon_threadsafe(teardown.cancel, "a second signal came")
            if running:
                raise KeyboardInterrupt  # this task may keep the loop from going on

    loop = asyncio.new_event_loop()
    previous_handlers = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    signal.signal(signal.SIGTERM, _handle_stop_signal)
    if previous_handlers[signal.SIGINT] != signal.SIG_IGN:  # it is ignored in the background of a shell script
        signal.signal(signal.SIGINT, _handle_stop_signal)

    # This is the loop that runs the server; it is set as the current loop
    # here, before any async work begins.  Services (AppService, DataService,
    # etc.) are instantiated in __main__ before this call, so a loop that a
    # service captures at construction time (asyncio.get_event_loop() in
    # __init__) is a different loop that never runs, and tasks created on it
    # never start.  Schedule background work on the running loop instead,
    # with run_in_background() inside a coroutine.
    asyncio.set_event_loop(loop)
    restored = False
    state_saved = True  # or there is nothing new to save
    try:
        run_in_background(app_svc.validate_requirements(), 'The check of the requirements')
        # the facts first: restoring the objects records on them which team they belong to
        loop.run_until_complete(knowledge_svc.restore_state())
        loop.run_until_complete(data_svc.restore_state())
        loop.run_until_complete(
            data_svc.remove_data_of_other_plugins([name for name in args.plugins if Plugin(name=name).enabled_next_start])
        )
        loop.run_until_complete(app_svc.keep_state())
        restored = True
        # before the contacts and the jobs: a new agent, or an operation that starts at once, needs them
        loop.run_until_complete(
            data_svc.store(
                Obfuscator(name='plain-text',
                           description='Does no obfuscation to any command, instead running it in plain text',
                           module='app.obfuscators.plain_text')
            )
        )
        loop.run_until_complete(
            data_svc.store(
                Obfuscator(name='base64',
                           description='Obfuscates commands in base64',
                           module='app.obfuscators.base64_basic')
            )
        )
        loop.run_until_complete(app_svc.register_contacts())
        loop.run_until_complete(app_svc.load_plugins(args.plugins))
        loop.run_until_complete(
            data_svc.load_data(
                loop.run_until_complete(data_svc.locate("plugins", dict(enabled=True)))
            )
        )
        loop.run_until_complete(
            app_svc.load_plugin_expansions(
                loop.run_until_complete(data_svc.locate("plugins", dict(enabled=True)))
            )
        )
        loop.run_until_complete(RestApi(services).enable())
        loop.run_until_complete(auth_svc.set_login_handlers(services))
        run_in_background(app_svc.start_sniffer_untrusted_agents(), 'The search for agents that have gone silent')
        run_in_background(app_svc.resume_operations(), 'Resuming the saved operations')
        run_in_background(app_svc.run_scheduler(), 'The scheduler')
        run_in_background(learning_svc.build_model(), 'Building the model of the learning service')
        run_in_background(app_svc.watch_ability_files(), 'The watch over the ability files')
        loop.run_until_complete(start_server())
        loop.run_until_complete(event_svc.fire_event(exchange="system", queue="ready"))
        if run_vue_server:
            loop.run_until_complete(start_vue_dev_server())
        logging.info("All systems ready.")
        print_rich_banner()
        loop.run_forever()
    except KeyboardInterrupt:
        stopping = True
        if restored:
            teardown = loop.create_task(services.get("app_svc").teardown(main_config_file=args.environment))
            logging.info("Stopping the server and saving its state.")
            _run_until_done(loop, teardown)
            state_saved = teardown.result()
        else:
            # The memory does not hold all of the saved state yet, so saving it would lose the rest.
            logging.info("Stopped before the saved state was loaded. The saved files stay as they are.")
    except FileDecryptionError:
        logging.error('Failed to decrypt saved Caldera state due to incorrect encryption key.\n'
                      ' - If the server was used here with --insecure or another --environment before, start it with --fresh '
                      'this time: that moves the old data to %s. Passwords and keys that it has shown stay valid.\n'
                      ' - If attempting to restore secure backup, verify that conf/local.yml exists with '
                      'correct encryption_key value, and that the server is being run without --insecure.\n'
                      ' - If attempting to restore insecure backup, verify that conf/default.yml exists '
                      'with correct encryption_key value, and that the server is being run with --insecure.\n'
                      ' - If correct encryption_key value cannot be recovered, rerun the server with --fresh '
                      'to disregard stored server state.', DATA_BACKUP_DIR)
        sys.exit(1)
    finally:
        # Cancel all pending tasks before shutdown to avoid resource leaks
        # and "Task was destroyed but it is pending!" warnings.
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            ended = asyncio.gather(*pending, return_exceptions=True)
            _run_until_done(loop, loop.create_task(asyncio.wait([ended], timeout=TASKS_STOP_TIMEOUT)))
        _run_until_done(loop, loop.create_task(loop.shutdown_asyncgens()))
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler or signal.SIG_DFL)
        loop.close()
        asyncio.set_event_loop(None)
    if not state_saved:
        sys.exit(1)  # the log says what could not be saved


def init_swagger_documentation(app):
    """Makes swagger documentation available at /api/docs for any endpoints
    marked for aiohttp_apispec documentation.
    """
    warnings.filterwarnings("ignore", message="Multiple schemas resolved to the name")
    aiohttp_apispec.setup_aiohttp_apispec(
        app=app,
        title="Apache Caldera",
        version=version.get_version(),
        swagger_path="/api/docs",
        url="/api/docs/swagger.json",
        static_path="/static/swagger",
    )
    app.middlewares.append(apispec_request_validation_middleware)
    app.middlewares.append(validation_middleware)


def get_ui_dev_address() -> str:
    """Get the address of the development server of the web interface, on the host that --uidev names."""
    return "http://" + args.uiDevHost + ":3000"


async def enable_cors(request, response):
    """Let pages from the development server of the web interface use this server: aiohttp calls this before it sends an answer.

    :param request: Request that is answered, not used
    :param response: Its answer, which gets the Access-Control headers
    """
    response.headers["Access-Control-Allow-Origin"] = get_ui_dev_address()
    response.headers["Access-Control-Allow-Credentials"] = "true"
    response.headers["Access-Control-Allow-Methods"] = (
        "GET, POST, PUT, PATCH, DELETE, OPTIONS, HEAD"
    )
    response.headers["Access-Control-Allow-Headers"] = (
        "Access-Control-Allow-Headers, Origin, Accept, X-Requested-With, Content-Type, Access-Control-Request-Method, Access-Control-Request-Headers"
    )


async def start_vue_dev_server():
    """Start the development server of the web interface beside this one and do not wait for it. If it cannot start, the log says why."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "npm", "run", "dev", stdout=sys.stdout, stderr=sys.stderr, cwd=MAGMA_PATH
        )
    except OSError as e:
        logging.error("The VueJS development server could not be started: %s", e)
        return
    logging.info("VueJS development server started (PID %s).", proc.pid)


def build_web_interface():
    """Build the web pages, and note what they are built from: a start after an update can tell then that they are old."""
    sources = doctor.read_page_sources(Path())
    subprocess.run(["npm", "run", "build"], cwd=MAGMA_PATH, check=True)
    try:
        write_file(doctor.PAGES_BUILT_FROM, json.dumps(sources))
    except OSError as e:
        logging.warning("After the next update, the server may not notice that the web pages are old: %s", e)


def _get_parser():

    def list_str(values):
        return values.split(",")

    parser = argparse.ArgumentParser(
        description=ASCII_BANNER,
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "-E",
        "--environment",
        required=False,
        default="local",
        help="Select an env. file to use",
    )
    parser.add_argument(
        "-l",
        "--log",
        dest="logLevel",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Set the logging level",
        default="INFO",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        required=False,
        default=False,
        help="remove object_store on start",
    )
    parser.add_argument(
        "-P",
        "--plugins",
        required=False,
        default=os.listdir("plugins"),
        help="Start up with a single plugin",
        type=list_str,
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        required=False,
        default=False,
        help='Start caldera with insecure default config values. Equivalent to "-E default".',
    )
    parser.add_argument(
        "--uidev",
        dest="uiDevHost",
        help="Start VueJS dev server for front-end alongside the caldera server. Provide hostname, i.e. localhost.",
    )
    parser.add_argument(
        "--build",
        action="store_true",
        required=False,
        default=False,
        help="Build the VueJS front-end to serve it from the caldera server.",
    )
    return parser


if __name__ == "__main__":
    sys.path.append("")

    parser = _get_parser()
    args = parser.parse_args()
    setup_logger(getattr(logging, args.logLevel))

    if args.insecure:
        logging.warning(
            "[orange_red1]--insecure flag set. Caldera will use the default user accounts in default.yml config file.[/orange_red1]",
            extra=COLORED,
        )
        args.environment = "default"
    elif args.environment == "local":
        ensure_local_config()

    main_config_path = "conf/%s.yml" % args.environment
    BaseWorld.apply_config("main", BaseWorld.strip_yml(main_config_path)[0], apply_hash=True,
                           overwrite_path=main_config_path)
    logging.info("Using main config from %s" % main_config_path)
    # a file with only comments holds no settings
    BaseWorld.apply_config("agents", add_new_agent_settings(next(iter(BaseWorld.strip_yml("conf/agents.yml")), None) or {}))
    BaseWorld.apply_config("payloads", BaseWorld.strip_yml("conf/payloads.yml")[0])
    warn_about_agent_names(BaseWorld.get_config(name="agents"))

    data_svc = DataService()
    knowledge_svc = KnowledgeService()
    contact_svc = ContactService()
    planning_svc = PlanningService(
        global_variable_owners=[
            Executor,
            Agent,
            Link,
            AppConfigGlobalVariableIdentifier,
        ]
    )
    rest_svc = RestService()
    auth_svc = AuthService()
    file_svc = FileSvc()
    learning_svc = LearningService()
    event_svc = EventService()

    def _get_size_mb(config_key, default):
        """Read a size in megabytes from the setting config_key of the main configuration; default if it is no whole number above zero."""
        try:
            val = int(BaseWorld.get_config(config_key))
            return val if val > 0 else default
        except (TypeError, ValueError):
            return default

    app_svc = AppService(
        application=web.Application(
            client_max_size=_get_size_mb('client_max_size_mb', 25) * 1024 * 1024,
            middlewares=[pass_option_middleware, app.api.v2.request_size_middleware]
        )
    )
    plugin_svc = PluginService(config_path=main_config_path)
    app_svc.register_subapp("/api/v2", app.api.v2.make_app(
        app_svc.get_services(),
        upload_max_size_mb=_get_size_mb('api_upload_max_size_mb', app.api.v2.DEFAULT_UPLOAD_MAX_SIZE_MB)
    ))
    init_swagger_documentation(app_svc.application)
    if args.uiDevHost:
        if os.path.exists(f"{MAGMA_PATH}") and len(os.listdir(MAGMA_PATH)) > 0:
            if not os.path.exists(f"{MAGMA_PATH}/dist"):
                logging.info("Building VueJS front-end.")
                build_web_interface()
                logging.info("VueJS front-end build complete.")
            app_svc.application.on_response_prepare.append(enable_cors)
            auth_svc.ui_dev_address = get_ui_dev_address()
        else:
            logging.warning(
                f"[bright_yellow]The `--uidev` flag was supplied, but the Caldera v5 Vue UI is not present."
                f" The Vue UI should be located in {MAGMA_PATH}. Use `--recursive` when cloning Caldera."
                f" Flag ignored; continuing with default server startup.[/bright_yellow]",
                extra=COLORED,
            )
            args.uiDevHost = False

    if args.build:
        if os.path.exists(f"{MAGMA_PATH}") and len(os.listdir(MAGMA_PATH)) > 0:
            logging.info("Building VueJS front-end.")
            subprocess.run(["npm", "install"], cwd=MAGMA_PATH, check=True)
            build_web_interface()
            logging.info("VueJS front-end build complete.")
        else:
            logging.warning(
                f"[bright_yellow]The `--build` flag was supplied, but the Caldera v5 Vue UI is not present."
                f" The Vue UI should be located in {MAGMA_PATH}. Use `--recursive` when cloning Caldera.[/bright_yellow]",
                extra=COLORED,
            )
    else:
        if os.path.exists(f"{MAGMA_PATH}") and len(os.listdir(MAGMA_PATH)) > 0 and not os.path.exists(f"{MAGMA_PATH}/dist"):
            logging.warning(
                "[bright_yellow]Caldera v5 Vue UI source detected, but not built components, and `--build` flag not supplied."
                " If attempting to start Caldera v5 with the UI for the first time, the `--build` flag must be"
                " supplied to trigger the building of the Vue source components.[/bright_yellow]",
                extra=COLORED,
            )
        elif not os.path.exists(f"{MAGMA_PATH}/dist"):
            logging.warning(
                f"[bright_yellow]Built Caldera v5 Vue components not detected, and `--build` flag not supplied."
                f" If attempting to start Caldera v5 with the UI for the first time, the `--build` flag and"
                f" Magma plugin (located in {MAGMA_PATH}) must be supplied to trigger the building of the Vue source components.[/bright_yellow]",
                extra=COLORED,
            )

    for old_part in doctor.find_old_parts(Path(), with_pages=not args.uiDevHost):  # the development server builds its own pages
        logging.error("%s %s", old_part.message, old_part.remedy)

    if args.fresh:
        logging.info(
            "[green]Fresh startup: resetting server data. See %s directory for data backups.[/green]",
            DATA_BACKUP_DIR,
            extra=COLORED,
        )
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(data_svc.destroy())
            loop.run_until_complete(knowledge_svc.destroy())
        finally:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()
            asyncio.set_event_loop(None)

    run_tasks(services=app_svc.get_services(), run_vue_server=args.uiDevHost)
