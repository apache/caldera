<!--
  Licensed to the Apache Software Foundation (ASF) under one
  or more contributor license agreements.  See the NOTICE file
  distributed with this work for additional information
  regarding copyright ownership.  The ASF licenses this file
  to you under the Apache License, Version 2.0 (the
  "License"); you may not use this file except in compliance
  with the License.  You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

  Unless required by applicable law or agreed to in writing,
  software distributed under the License is distributed on an
  "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
  KIND, either express or implied.  See the License for the
  specific language governing permissions and limitations
  under the License.
-->

[![Release](https://img.shields.io/badge/dynamic/json?color=blue&label=Release&query=tag_name&url=https%3A%2F%2Fapi.github.com%2Frepos%2Fapache%2Fcaldera%2Freleases%2Flatest)](https://github.com/apache/caldera/releases/latest)
[![Testing Status](https://github.com/apache/caldera/actions/workflows/quality.yml/badge.svg?branch=master)](https://github.com/apache/caldera/actions/workflows/quality.yml?query=branch%3Amaster)
[![Security Status](https://github.com/apache/caldera/actions/workflows/security.yml/badge.svg?branch=master)](https://github.com/apache/caldera/actions/workflows/security.yml?query=branch%3Amaster)
[![codecov](https://codecov.io/gh/apache/caldera/branch/master/graph/badge.svg)](https://codecov.io/gh/apache/caldera)
[![Documentation Status](https://readthedocs.org/projects/caldera/badge/?version=stable)](http://caldera.readthedocs.io/?badge=stable)

# Apache Caldera (Incubating)

Apache Caldera™ (Incubating) is a cyber security platform designed to easily automate adversary emulation, assist manual red-teams, and automate incident response.

It is built on the [MITRE ATT&CK® framework](https://attack.mitre.org/) and was originally developed at MITRE.

The framework consists of two components:

1) **The core system**. This is the framework code, consisting of what is available in this repository. Included is
an asynchronous command-and-control (C2) server with a REST API and a web interface.
2) **Plugins**. These repositories expand the core framework capabilities and providing additional functionality. Examples include agents, reporting, collections of TTPs and more.

## Resources & Socials
* 📜 [Documentation, training, and use-cases](https://caldera.readthedocs.io/en/latest/)
* 🎬 [Tutorial Videos](https://www.youtube.com/playlist?list=PLF2bj1pw7-ZvLTjIwSaTXNLN2D2yx-wXH)
* ✍️ [MITRE's Caldera blog, from before incubation](https://medium.com/@mitrecaldera/welcome-to-the-official-mitre-caldera-blog-page-f34c2cdfef09)
* 🌐 [Homepage](https://caldera.apache.org)


## Plugins

:star: Create your own plugin! Plugin generator: **[Skeleton](https://github.com/mitre/skeleton)** :star:

### Default
These plugins are separate repositories under [github.com/mitre](https://github.com/mitre), outside the ASF. This repository includes them as git submodules, each pinned to a fixed commit, and the source release lists those commits in `plugin-revisions.txt`.
- **[Access](https://github.com/mitre/access)** (red team initial access tools and techniques)
- **[Atomic](https://github.com/mitre/atomic)** (Atomic Red Team project TTPs)
- **[Builder](https://github.com/mitre/builder)** (dynamically compile payloads)
- **[Compass](https://github.com/mitre/compass)** (ATT&CK visualizations)
- **[Debrief](https://github.com/mitre/debrief)** (operations insights)
- **[Emu](https://github.com/mitre/emu)** (CTID emulation plans)
- **[Fieldmanual](https://github.com/mitre/fieldmanual)** (documentation)
- **[GameBoard](https://github.com/mitre/gameboard)** (visualize joint red and blue operations)
- **[Human](https://github.com/mitre/human)** (create simulated noise on an endpoint)
- **[Magma](https://github.com/mitre/magma)** (VueJS UI for Caldera v5)
- **[Manx](https://github.com/mitre/manx)** (shell functionality and reverse shell payloads)
- **[Response](https://github.com/mitre/response)** (incident response)
- **[Sandcat](https://github.com/mitre/sandcat)** (default agent)
- **[SSL](https://github.com/mitre/SSL)** (enable https for caldera)
- **[Stockpile](https://github.com/mitre/stockpile)** (technique and profile storehouse)
- **[Training](https://github.com/mitre/training)** (certification and training course)

### More
These plugins are not included in this repository or its source release. They are maintained in their own repositories; install the ones you need yourself.
- **[Arsenal](https://github.com/mitre-atlas/arsenal)** (MITRE ATLAS techniques and profiles)
- **[BountyHunter](https://github.com/fkie-cad/bountyhunter)** (The Bounty Hunter)
- **[Caldera for OT](https://github.com/mitre/caldera-ot)** (ICS/OT capabilities for Caldera)
- **[CalTack](https://github.com/mitre/caltack.git)** (embedded ATT&CK website)
- **[SAML](https://github.com/mitre/saml)** (SAML authentication)

## Requirements

These requirements are for the computer running the core framework:

* Any Linux or MacOS
  * Python 3.11+ (with Pip3)
* Recommended hardware to run on is 8GB+ RAM and 2+ CPUs
* Recommended: [GoLang 1.26+](https://go.dev/doc/install) to dynamically compile GoLang-based agents. GoLang 1.21 to 1.25 also works when the computer has Internet access: it then downloads the newer version by itself.
* Node.js 22.12 or later, to build the web UI. Node.js 26 LTS is recommended.

## Installation

Note: we HIGHLY recommend installing Caldera in a Python virtual environment to avoid issues with pip packages. You can use an existing environment if you wish or create a new one from scratch:
```Bash
python3 -m venv .calderavenv
source .calderavenv/bin/activate
```

### Get a release

Official releases of Apache Caldera are source archives. Download `apache-caldera-x.x.x-incubating-src.tar.gz` from the [Apache download servers](https://www.apache.org/dyn/closer.lua/incubator/caldera/), where x.x.x is the version. Its signature (`.asc`) and checksum (`.sha512`) are in the folder of the version at <https://downloads.apache.org/incubator/caldera/>, and the project's `KEYS` file is beside those folders. [Check the archive](https://www.apache.org/info/verification.html) with them before you use it. Then unpack it:
```Bash
tar -xzf apache-caldera-x.x.x-incubating-src.tar.gz
cd apache-caldera-x.x.x-incubating
```

The archive holds the core framework only. The plugin directories in it are empty, and the server needs the plugins to start. The file `plugin-revisions.txt` in the archive lists the repository and the exact commit of each plugin for that release. To fetch them, run this in the top directory of the unpacked archive:
```Bash
grep -v '^#' plugin-revisions.txt | while read -r dir commit url; do
    if [ ! -e "$dir/.git" ]; then
        git clone "$url" "$dir" || break
    fi
    git -C "$dir" fetch origin "$commit" || break
    git -C "$dir" checkout --detach "$commit" || break
done
```
If a plugin cannot be fetched, the loop stops after the error message from Git. Run it again to continue: plugins that were already cloned are reused.

Continue with [Install and start](#install-and-start).

### Get the development version

To work on Caldera itself, clone the Git repository instead. Its branches hold unreleased code that has not been voted on; use a release for anything else. The recursive clone also fetches the plugins, at the commits that the core repository pins:
```Bash
git clone https://github.com/apache/caldera.git --recursive
cd caldera
```
To get the code of a released version with its plugins, add `--branch x.x.x` to the `git clone` command.

### Install and start

Concise steps, in the top directory of the unpacked archive or of the clone:
```Bash
pip3 install -r requirements.txt
pip3 install -r plugins/fieldmanual/requirements.txt
pip3 install -r plugins/training/requirements.txt
pip3 install lxml==6.2.1
python3 tools/fetch_webfonts.py
python3 server.py --insecure --build
```
The fieldmanual, training and debrief plugins, which are enabled by default, need the packages in the second to fourth line. The `fetch_webfonts.py` step installs icon fonts for plugins from elsewhere; you can leave it out. All are explained below.

Full steps:
First, install the PIP requirements:
```Bash
pip3 install -r requirements.txt
```

LDAP login is optional. To use it, also install the LDAP requirements, which are kept in a separate file because the `ldap3` package is licensed under the LGPL 3.0:
```Bash
pip3 install -r requirements-ldap.txt
```

Some plugins have their own `requirements.txt`. Install it for each one you enable, except as noted for debrief and stockpile below. The fieldmanual plugin is enabled by default and builds the documentation with its requirements:
```Bash
pip3 install -r plugins/fieldmanual/requirements.txt
```
The training plugin is enabled by default and needs its requirements. The debrief plugin needs `reportlab` from the same file:
```Bash
pip3 install -r plugins/training/requirements.txt
```
The debrief plugin is enabled by default and does not load without `reportlab` and `lxml`:
```Bash
pip3 install lxml==6.2.1
```
The debrief plugin's `requirements.txt` also lists `svglib`, which draws the graphs in debrief's PDF reports. `svglib` is licensed under the LGPL 3.0 and is optional: without it, debrief still builds PDF reports, with a note in place of each graph. To add the graphs, install the plugin's full requirements:
```Bash
pip3 install -r plugins/debrief/requirements.txt
```
The stockpile plugin, also enabled by default, loads without its `requirements.txt`. Only its `.donut` payloads need `donut-shellcode`, which does not install on ARM Macs, and only its `steganography` obfuscator needs `requests`.

These commands apply to an installation on the host. The Docker images include neither `ldap3` nor `svglib`. See [Docker Installation](#docker-installation) for how to add them to an image. They do not include `donut-shellcode` either, so stockpile's `.donut` payloads do not work there.

The web interface and the plugins that come with Caldera do not need the Font Awesome Free 5.15.3 web fonts. Other plugins that bring an HTML page of their own can draw icons with them. The fonts are licensed under the SIL Open Font License 1.1 and are not included in this repository or in the source release. Install them into `static/css/webfonts/` with:
```Bash
python3 tools/fetch_webfonts.py
```
The script downloads the `@fortawesome/fontawesome-free` 5.15.3 package from the npm registry and checks its SHA-512 digest before it copies the fonts. Without network access, download `fontawesome-free-5.15.3.tgz` elsewhere and run `python3 tools/fetch_webfonts.py --from-file fontawesome-free-5.15.3.tgz`. Without the fonts, Caldera works, but icons on those pages show as empty boxes. The Docker image installs them while it is built.

Finally, start the server.
```Bash
python3 server.py --insecure --build
```

The first start takes longer. The atomic plugin, enabled by default, downloads the Atomic Red Team library from github.com (about 140 MB, more than 500 MB on disk) and imports it. The log does not show this, and the web interface answers only when the log says `All systems ready`. Without network access, Caldera starts without the atomic abilities and tries again at the next start.

The `--build` flag automatically installs any VueJS UI dependencies, bundles the UI into a dist directory and is served by the Caldera server. Use the `--build` flag again after you update Caldera, add a plugin or change the UI; without it, the server keeps showing the UI that was built last. Once started, log into http://localhost:8888 using the default credentials red/admin. Then go into Plugins -> Training and complete the capture-the-flag style training course to learn how to use Caldera.

With `--insecure`, the server uses the accounts and keys in `conf/default.yml`. Without it, the first start creates `conf/local.yml` with random passwords and keys, and shows the login passwords and API keys once; the file holds only their hashes. To set your own, stop the server, write the new value into the file as plain text and start the server again. Data that was saved with `--insecure` cannot be read without it: the first start without it then ends, so start again with `--fresh`, which moves that data to `data/backup`. The passwords and keys that were shown stay valid.

To update an installation, see [Update an installation](#update-an-installation).

If you prefer to not use the new VueJS UI, revert to Caldera v4.2.0. Correspondingly, do not use the `--build` flag for earlier versions as not required.

**Additionally, please note [security recommendations](#security) for deploying Caldera.**

### Install packages only for the plugins you use

The dependency installer reads the enabled plugins and installs the core packages
together with those that each plugin lists in its own `requirements.txt`. For debrief
this includes the optional `svglib`, which is licensed under the LGPL 3.0. In an
active virtual environment, from the Caldera directory:

```Bash
python3 -B -m app.utility.install_dependencies            # show the plan
python3 -B -m app.utility.install_dependencies --install  # run pip
```

Without `--install` nothing is installed. The plugins come from `conf/local.yml`,
or from `conf/default.yml` before the first server start; use `--config` for another
file. Reading a configuration needs PyYAML. In a new environment, name the plugins
instead:

```Bash
python3 -B -m app.utility.install_dependencies --plugins sandcat,stockpile --install
```

All files go to pip in one call, so that it can find versions that fit together. If
one package cannot be installed, pip installs none of them, not even the core ones.
For example, Stockpile's `donut-shellcode` does not install on ARM Macs. You can leave
out the packages of such a plugin. Stockpile still loads without its packages, but
its `.donut` payloads and its `steganography` obfuscator need them:

```Bash
python3 -B -m app.utility.install_dependencies --skip-requirements stockpile --install
```

Every selected plugin must be checked out. Its code is not run. Packages that are
already installed are not removed, and packages listed in core's `requirements.txt`
are always included. `--json` prints the plan as JSON. LDAP login, the icon fonts
and the web interface have their own steps above.

The server tries to load every directory in `plugins/`, enabled or not. To load only
the plugins in the plan, pass the `--plugins` list that the installer prints to
`server.py`.

### Installation diagnostics

From the Caldera directory, run the installation doctor before starting the server
or when troubleshooting an incomplete installation:

```Bash
python3 -B -m app.utility.doctor
python3 -B -m app.utility.doctor -E default --json
```

The doctor checks the server platform, Python version, installed Python package
versions, plugin entrypoints, whether the plugins and the built Magma interface
are as new as this version of Caldera needs, and access to the local
`conf` and data directories. It names required settings that the configuration
lacks. It reports Go availability and, when the interface needs building, Node.js
and npm availability.

Node.js is compared with the versions that Magma and its locked Vite accept, and
Go with the `go` line in Sandcat's `gocat/go.mod`. A version that does not fit is
a `WARN`, because the server starts without them. So is a requirement the doctor
cannot read or evaluate: it understands comparisons such as `>=22.12.0`, caret
ranges such as `^20.19.0`, and `||` between them. The npm version is only
displayed. The Go check does not download another toolchain.

It runs without importing the server or executing plugin code, and does not
install dependencies, generate credentials, or change configuration or operation
data. Missing `packaging` or `PyYAML` is reported without preventing the other
checks from running. `-B` also prevents Python from writing bytecode caches.

`-E` selects `conf/<environment>.yml`. The default is `local`; if `local.yml` has
not been generated yet, the doctor checks `default.yml` and reports a warning.
Credentials and YAML error excerpts are not printed.

Results use `PASS`, `WARN`, and `FAIL`, with suggested actions for problems. `FAIL`
means an unsupported or broken installation, such as a stray file in `plugins/`
that makes the server exit, or old plugins or web pages that an update has left
behind. `WARN` means the server starts without a feature, for example when the web
interface or a plugin's packages are missing. The
exit code is **0** when no checks fail (warnings are allowed), **1** when a check
fails, and **2** for invalid command arguments. `--json` emits the same checks and
summary as JSON. LDAP dependencies are checked, as warnings, when LDAP is
configured. Requirement files with pip directives, URLs,
or extras are reported as unchecked rather than installed or followed.

These are installation checks, not a server health test: they do not verify
network reachability, import every package, or execute abilities.

### Validate a main configuration

Check a main server configuration before starting Caldera:

```Bash
python3 -B -m app.utility.config_validator conf/default.yml
python3 -B -m app.utility.config_validator conf/local.yml --json
```

With no file argument, the validator checks `conf/local.yml`. A missing file is
reported as an error; it does not fall back to a different configuration.
Text diagnostics use `file:line:column`, identify the field and suggest a fix.
For example, a boolean or out-of-range `port` is rejected with a recommendation
to use an integer from 1 to 65535. Missing fields are reported at the start of
the file (line 1, column 1). JSON contains `file`, `valid` and a list of structured `problems`.
Exit codes are 0 for valid checked fields, 1 for validation/read/dependency errors,
and 2 for invalid command arguments.

The validator checks YAML syntax, duplicate explicit keys (including nested
mappings), required `host`, `port`, `plugins`, `users`, `ability_refresh`,
`requirements`, `crypt_salt` and `encryption_key` fields, common string settings, positive interval/upload
settings, a positive (possibly fractional) `session_expiration_days`, the
`requirements` mapping (each entry a mapping with a `version`), user mappings, plugin names and host trait lists. Unknown extension keys and YAML merges are allowed. It accepts
UTF-8 files up to 1 MiB and uses PyYAML from `requirements.txt`; missing PyYAML
produces a diagnostic. Credential values and source excerpts are not printed.

The validator is stricter than the server about numbers: the server converts
quoted values such as `port: "8888"` or `ability_refresh: "60"`, but the
validator rejects them. Write numbers without quotes.

Validation does not start the server or change the file. It checks the main
configuration structure, not plugin-specific schemas, network connectivity or
credential validity. The server's startup behavior is unchanged.

### Support diagnostic bundle

Preview a support report as JSON, then create a new ZIP when ready:

```Bash
python3 -B -m app.utility.support_bundle -E local
python3 -B -m app.utility.support_bundle -E local --output support-bundle.zip
python3 -B -m app.utility.support_bundle --log logs/server.log --output support-with-log-summary.zip
```

The collector works independently of server startup and reports missing
dependencies instead of importing the server or executing plugins. PyYAML is
optional for collection; if unavailable, configuration status says so. `-E`
selects a name in `conf/`; missing `local.yml` falls back to `default.yml` and is
marked in the report. Nothing is uploaded. Review the preview before sharing.

The archive contains only generated JSON reports:

- `manifest.json`: schema version, UTC collection time and omission policy.
- `environment.json`: OS family/architecture, Python and Caldera versions,
  current commit SHA when the Caldera folder is the root of a Git repository, a fixed list of public package versions,
  and Node/npm/Go version probe results. Custom version strings are omitted.
- `configuration.json`: bounded numeric main settings, host-binding category,
  recognized enabled plugin names and credential-field presence booleans.
  Quoted decimals such as `ability_refresh: "60"` are reported as the numbers
  Caldera applies, and `session_expiration_days` may be fractional.
  Arbitrary configuration fields, values, custom plugin names and users are omitted.
- `plugins.json`: entrypoint presence for known plugins and Magma build presence.
- `filesystem.json`: directory presence/access checks for the current process.
- `logs/summary-N.json`: counts of severity tokens and fixed failure categories
  for each explicitly selected log. These are approximate text counts, not parsed events.

Raw configuration, raw log lines, source filenames, absolute paths, hostnames,
usernames, environment variables, Git remotes, sessions, operation data, SSH
keys and payload contents are not copied. Logs are deliberately summarized
instead of using a secret-pattern denylist, which could miss unlabelled tokens.
The collector reads regular files only: at most 1 MiB of configuration and the last 1 MiB of each of
up to five explicitly named log files. Missing or invalid inputs produce safe
status fields without source excerpts. Version commands time out after five
seconds; Go probing disables toolchain downloads.

Without `--output`, the command only prints a preview. With `--output`, it
exclusively creates a new `.zip`, refuses existing files, and prints its SHA-256.
On POSIX the archive requests mode 0600 (effective permissions depend on the filesystem and umask); it is not
encrypted. Exit code 0 means preview/archive collection succeeded, including
reports with unavailable inputs; 1 means archive creation failed; 2 indicates
invalid arguments. No raw intermediate files are created. This is a bounded
support snapshot, not a full installation health check or a general-purpose
log redactor; software versions and recognized plugin presence remain visible.

### Update an installation

1. Agents that use the SSH tunnel leave it while the server is away, and then contact the address of the server directly. If they must not do that, kill them on the agents page first, and wait until each has made contact once more (at most its longest sleep time). Then stop the server and keep the whole old folder, here `../caldera-old`: it is your way back. In the parent folder, copy it there: `mkdir caldera-old && cp -Rp caldera/. caldera-old`, with the name of your folder for `caldera`. If this says that `caldera-old` exists, rename that one first and run it again; otherwise step 5 brings back older data.
1. In the old folder, list the abilities, profiles and settings that were changed in the plugins (`!!` marks a file or folder that Git ignores):
   ```Bash
   for p in plugins/*; do echo "$p"; git -C "$p" status --short --ignored -- conf data; done
   ```
1. Source package: [get the new release](#get-a-release) in the same parent folder. Git clone: run this in the clone, with the new version for x.x.x:
   ```Bash
   git stash && git submodule foreach 'git stash'
   git fetch https://github.com/apache/caldera.git tag x.x.x
   git checkout x.x.x
   git submodule update --init --recursive
   ```
   For the development version, run `git checkout master` and `git pull` instead of the second and third line. The last line is still needed: `git pull` alone leaves the plugins at their old commits.
1. Check the plugins, because the server also starts with old ones; it names them then in an `ERROR` line. Git clone: no line of `git submodule status` may start with `+` or `-`. Source package: this must print nothing:
   ```Bash
   grep -v '^#' plugin-revisions.txt | while read -r dir commit url; do git -C "$dir" rev-parse HEAD | grep -q "$commit" || echo "$dir"; done
   ```
1. In the new version, run `cp -Rp ../caldera-old/conf ../caldera-old/data .` to bring back your accounts, settings (`conf/default.yml` if you start with `--insecure`) and data. Then copy the files from step 2 that you changed yourself.
1. Repeat [Install and start](#install-and-start) in your virtual environment, with `--build`, but leave out `--insecure` if your accounts are in `conf/local.yml`. After the packages and before the server, run the [doctor](#installation-diagnostics):
   ```Bash
   python3 -B -m app.utility.doctor
   ```
   No line may start with `[FAIL]`, except the one of `web-ui`, because `--build` makes the web pages anew. A `[WARN]` line about the `requirements.txt` of fieldmanual, training or debrief means that packages of this plugin are missing or in the wrong version; only `svglib` is optional.

   The release notes say what else a version needs.

Do not leave out a part of the last step:

* **The packages.** With those of 5.3.0, the server stops at once and names them. With others that are too old it can start, but without some functions. For example, when AsyncSSH is too old, the log says `Error starting SSH server` and there is no SSH tunnel. After about 45 seconds, the agents that use the tunnel then contact the address of the server directly, in plain HTTP if it starts with `http://`.
* **`--build`.** Without it, a Git clone keeps showing the web interface that was built last, and the server names it in an `ERROR` line. A new source package then has no web interface.

Agents that use the SSH tunnel also leave it after three failed contacts, for example while the server is away for an update, and do not go back to it by themselves. Start them again.

At each start, an `ERROR` line names plugins, Python packages and built web pages that are older than this version of Caldera needs, and says how to update them. Plugins that do not belong to Caldera are not compared, and neither is a plugin without its `.git` folder.

## Docker Installation

Local build: [get a release](#get-a-release) and fetch its plugins as described above (or, for development, make a recursive clone). Then run this in its top directory:
```sh
docker build --build-arg VARIANT=full -t caldera .
docker run -it -p 8888:8888 caldera
```

Adjust the port forwarding (`-p`) and build args (`--build-arg`) as desired to make ports accessible or change the Caldera variant. The ports that you expose depend on which contacts you plan on using (see `Dockerfile` and `docker-compose.yml` for reference).

No Apache Caldera container image is published yet, so build the image yourself as shown above.

To gracefully terminate your docker container, do the following:
```sh
# Find the container ID for your docker container running Caldera
docker ps

# Stop the container
docker stop <container ID>
```

There are two variants available, *full* and *slim*. The *slim* variant doesn't include files necessary for the `emu` and `atomic` plugins, which will be downloaded on-demand if the plugins are ever enabled. The *full* variant is suitable for operation in environments without an internet connection, apart from the `emu` payloads described below.

The `emu` plugin's emulation plans use third-party tools that its `download_payloads.sh` script fetches. Some of their licenses do not allow redistribution, so images leave them out by default. To include them in an image for your own use, add `--build-arg EMU_PAYLOADS=true` to `docker build`, and do not redistribute that image. You can also run the script in a running container: `docker exec <container ID> sh -c 'cd plugins/emu && ./download_payloads.sh'`.

The Docker images of version 5.4.0 and later leave out two packages that are licensed under the LGPL 3.0: `ldap3`, which LDAP login needs, and `svglib`, which draws the graphs in the PDF reports of the debrief plugin. Without `svglib`, debrief still builds PDF reports, with a note in place of each graph. Installing those packages on the host does not add them to a container. To use these features with Docker, build your own image on top of the Caldera image you built and install the files you need. Both files are in the image's working directory, `/usr/src/app`. Save the following as `Dockerfile.extended`, keeping only the lines you need:
```Dockerfile
FROM caldera
# LDAP login
RUN pip3 install --break-system-packages --no-cache-dir -r requirements-ldap.txt
# Graphs in the PDF reports of the debrief plugin
RUN pip3 install --break-system-packages --no-cache-dir -r plugins/debrief/requirements.txt
```
Then build and run it:
```sh
docker build -t caldera-extended -f Dockerfile.extended .
docker run -it -p 8888:8888 caldera-extended
```
The `FROM` line names the image built above (`caldera`); use your own image name if you chose another.

**Docker Container Notes**
- The Caldera container will automatically generate keys/usernames/password on first start and show the login passwords and API keys once, in its output (`docker logs <container ID>`). The configuration file holds only their hashes.
- If you wish to override the default configuration or avoid automatically generated keys/passwords, consider bind-mounting your own configuration file with the `-v <your_path>/conf.yml:/usr/src/app/conf/local.yml` flag.
- Data stored by Caldera is ephemeral by default. If you wish to make it persistent, use docker volumes and/or bind mounts (`-v <path_to_your_data_or_volume_name>:/usr/src/app/data/`). Ensure that the directory structure is the same as in the `data/` directory on GitHub, as Caldera will refuse to create these sub-directories if they are missing. Lastly, make sure that the configuration file is also made persistent to prevent issues with encryption keys.
- The `builder` plugin will not work within Docker.
- If you wish to modify data used by the `atomic` plugin, clone the `Atomic Red Team` repository outside the container, apply your modifications and bind-mount it (`-v`) to `/usr/src/app/plugins/atomic/data/atomic-red-team` within the container.
- If you wish to modify data used by `emu`, clone the `adversary_emulation_library` repository locally and bind-mount it (`-v`) to `/usr/src/app/plugins/emu/data/adversary-emulation-plans`.

**Additionally, please note [security recommendations](#security) for deploying Caldera.**

### User Interface Development

If you'll be developing the UI, there are a few more additional installation steps.

**Requirements**  
* Node.js 22.12 or later. Node.js 26 LTS is recommended.

**Setup**

1. Fetch the Magma submodule if you haven't already: `git submodule update --init plugins/magma`
1. Install NodeJS dependencies: `cd plugins/magma && npm install && cd ../..`
1. Start the Caldera server with an additional flag: `python3 server.py --uidev localhost`

Your Caldera server is available at http://localhost:8888 as usual, but there will now also be a hot-reloading development server for the VueJS front-end at http://localhost:3000. Its pages get their data from the Caldera server. Both logs from the server and the front-end will display in the terminal you launched the server from.

## Security

The Caldera team highly recommends standing up the Caldera server on a secure environment/network, and not exposing it to the internet. The Caldera server does not have a hardened and thoroughly pentested web application interface, but only basic authentication and security features. Run Caldera only on secure environments and do not rely on Caldera's own security protocols for proper cyber security.

Every new agent first runs the "Bootstrap Abilities" of the agent settings (agents page, Configuration). By default this is "Avoid logs" of the stockpile plugin: on Linux and macOS it empties the `~/.bash_history` of the user who runs the agent, and nothing brings it back. To keep that file, remove the ability there before you start an agent.

### Vulnerability Disclosures

To report a security issue, see [SECURITY.md](SECURITY.md). Apache Caldera follows the [Apache Software Foundation security process](https://www.apache.org/security/). Please do not report security issues in public GitHub issues.

#### Recent Vulnerability Disclosures

`🚨Security Notice🚨`: (17 Feb 2025 10:00 EST) Please pull v5.1.0+ for a recent security patch for [CVE-2025-27364](https://www.cve.org/CVERecord?id=CVE-2025-27364). Please update your Caldera instance, especially if you host Caldera on a publicly accessible network. [Vulnerability walkthrough on MITRE's Caldera blog.](https://medium.com/@mitrecaldera/mitre-caldera-security-advisory-remote-code-execution-cve-2025-27364-5f679e2e2a0e)

## Cryptographic Software Notice

Apache Caldera uses cryptographic software through third-party libraries. They are installed separately, and this distribution does not include their code. The country in which you currently reside may have restrictions on the import, possession, use, and/or re-export to another country, of encryption software. BEFORE using any encryption software, please check your country's laws, regulations and policies concerning the import, possession, or use, and re-export of encryption software, to see if this is permitted. See <http://www.wassenaar.org/> for more information.

The following provides more details on the cryptographic software Apache Caldera uses:

- Apache Caldera uses [pyca/cryptography](https://cryptography.io/), which is built on [OpenSSL](https://www.openssl.org/), to encrypt and decrypt stored files and payloads (Fernet, AES, PBKDF2).
- Apache Caldera uses [AsyncSSH](https://github.com/ronf/asyncssh) for the SSH tunnel contact, an SSH server that agents can connect through.

## Contributing

Refer to our [contributor documentation](CONTRIBUTING.md).

## Disclaimer

Apache Caldera (incubating) is an effort undergoing incubation at The Apache Software Foundation (ASF), sponsored by the Apache Incubator. Incubation is required of all newly accepted projects until a further review indicates that the infrastructure, communications, and decision-making process have stabilized in a manner consistent with other successful ASF projects. While incubation status is not necessarily a reflection of the completeness or stability of the code, it does indicate that the project has yet to be fully endorsed by the ASF.

See the [DISCLAIMER-WIP](DISCLAIMER-WIP) file for the full disclaimer and the list of known issues.

## Trademarks

Apache Caldera and Apache are either registered trademarks or trademarks of The Apache Software Foundation in the United States and other countries.

MITRE ATT&CK and ATT&CK are registered trademarks of The MITRE Corporation.
