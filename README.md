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

Enabled by default: access, atomic, compass, debrief, fieldmanual, manx, response, sandcat, stockpile and training. Add others to the `plugins` list in `conf/local.yml`.

### More
These plugins are maintained in their own repositories. Install the ones you need from there.
- **[Arsenal](https://github.com/mitre-atlas/arsenal)** (MITRE ATLAS techniques and profiles)
- **[BASTION](https://github.com/seosamuel02/caldera-bastion)** (Wazuh SIEM detection validation)
- **[BountyHunter](https://github.com/fkie-cad/bountyhunter)** (The Bounty Hunter)
- **[Caldera for OT](https://github.com/mitre/caldera-ot)** (ICS/OT capabilities for Caldera)
- **[CalTack](https://github.com/mitre/caltack.git)** (embedded ATT&CK website)
- **[SAML](https://github.com/mitre/saml)** (SAML authentication)

## Requirements

These requirements are for the computer running the core framework:

* Any Linux or MacOS
  * Python 3.11+ (with Pip3)
* Caldera can also run on Windows; this setup is not fully tested.
* Recommended hardware to run on is 8GB+ RAM and 2+ CPUs
* Recommended: [GoLang 1.26+](https://go.dev/doc/install) to dynamically compile GoLang-based agents. GoLang 1.21 to 1.25 downloads that version by itself when the computer has Internet access.
* Node.js 22.12 or later, to build the web UI. Node.js 26 LTS is recommended.

Agents run on Windows, Linux and MacOS.

## Installation

Note: we HIGHLY recommend installing Caldera in a Python virtual environment. Use an existing one or create it:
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

The archive holds the core framework. The server needs the plugins to start: `plugin-revisions.txt` in the archive lists the repository and the exact commit of each plugin for that release. To fetch them, run this in the top directory of the unpacked archive:
```Bash
grep -v '^#' plugin-revisions.txt | while read -r dir commit url; do
    if [ ! -e "$dir/.git" ]; then
        git clone "$url" "$dir" || break
    fi
    git -C "$dir" fetch origin "$commit" || break
    git -C "$dir" checkout --detach "$commit" || break
done
```
The loop stops at an error message from Git. Run it again to continue.

Continue with [Install and start](#install-and-start).

### Get the development version

To work on Caldera itself, clone the Git repository. Its branches hold unreleased code for developers, before the vote of the project; use a release for everything else. The recursive clone also fetches the plugins, at the commits that the core repository pins:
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
python3 server.py --insecure --build
```
The second to fourth line install the packages of the fieldmanual, training and debrief plugins, which are enabled by default.

Full steps:
First, install the PIP requirements:
```Bash
pip3 install -r requirements.txt
```

To use LDAP login, also install the LDAP requirements. They have their own file because the `ldap3` package is licensed under the LGPL 3.0:
```Bash
pip3 install -r requirements-ldap.txt
```

Some plugins have their own `requirements.txt`. Install it for each one you enable. These plugins are enabled by default:

* Fieldmanual builds the documentation:
  ```Bash
  pip3 install -r plugins/fieldmanual/requirements.txt
  ```
* Training, and `reportlab` for debrief:
  ```Bash
  pip3 install -r plugins/training/requirements.txt
  ```
* Debrief needs `lxml` and `reportlab`:
  ```Bash
  pip3 install lxml==6.2.1
  ```
  `svglib` is optional and draws the graphs in debrief's PDF reports; a report made with the packages above has a note in place of each graph. `svglib` is licensed under the LGPL 3.0. To add the graphs, install the plugin's full requirements:
  ```Bash
  pip3 install -r plugins/debrief/requirements.txt
  ```
* Stockpile loads with the core packages. Its `requirements.txt` adds `donut-shellcode` for `.donut` payloads and `requests` for the `steganography` obfuscator. On ARM Macs, install `requests` alone.

These commands are for an installation on the host. For an image, see [Docker Installation](#docker-installation).

Other plugins that bring an HTML page of their own can draw icons with the Font Awesome Free 5.15.3 web fonts, which are licensed under the SIL Open Font License 1.1. To install the fonts into `static/css/webfonts/`:
```Bash
python3 tools/fetch_webfonts.py
```
The script downloads the `@fortawesome/fontawesome-free` 5.15.3 package from the npm registry and checks its SHA-512 digest. For a computer without Internet access, download `fontawesome-free-5.15.3.tgz` elsewhere and run `python3 tools/fetch_webfonts.py --from-file fontawesome-free-5.15.3.tgz`. The Docker image installs the fonts while it is built.

Finally, start the server.
```Bash
python3 server.py --insecure --build
```

At the first start, the atomic plugin, enabled by default, downloads the Atomic Red Team library from github.com (about 140 MB, more than 500 MB on disk) and imports it. The web interface answers when the log says `All systems ready`. Without Internet access, Caldera starts with the abilities of the other plugins and tries the download again at the next start.

The `--build` flag automatically installs any VueJS UI dependencies, bundles the UI into a dist directory and is served by the Caldera server. Use the `--build` flag again after you update Caldera, add a plugin or change the UI. Once started, log into http://localhost:8888 using the default credentials red/admin. Then go into Plugins -> Training and complete the capture-the-flag style training course to learn how to use Caldera.

With `--insecure`, the server uses the accounts and keys in `conf/default.yml`. For your own accounts, start it with `python3 server.py --build`: the first start creates `conf/local.yml` with random passwords and keys, and shows the login passwords and API keys once; the file holds their hashes. To change one, stop the server, write the new value into the file as plain text and start the server again.

Data that was saved with `--insecure` is encrypted with the key in `conf/default.yml`. When there is such data, the first start with `conf/local.yml` ends: start again with `--fresh`, which moves that data to `data/backup`. The passwords and keys that were shown stay valid.

To update an installation, see [Update an installation](#update-an-installation).

**Additionally, please note [security recommendations](#security) for deploying Caldera.**

### Install packages only for the plugins you use

The dependency installer installs the core packages together with those that each
enabled plugin lists in its own `requirements.txt`. For debrief this includes the
optional `svglib`, which is licensed under the LGPL 3.0. In an active virtual
environment, from the Caldera directory:

```Bash
python3 -B -m app.utility.install_dependencies            # show the plan
python3 -B -m app.utility.install_dependencies --install  # run pip
```

The plugins come from `conf/local.yml`, or from `conf/default.yml` before the first
server start; use `--config` for another file. In a new environment, name the plugins:

```Bash
python3 -B -m app.utility.install_dependencies --plugins sandcat,stockpile --install
```

On ARM Macs, leave out the packages of stockpile, which hold `donut-shellcode`:

```Bash
python3 -B -m app.utility.install_dependencies --skip-requirements stockpile --install
```

All files go to pip in one call: pip installs every package of the plan, or stops with
an error and installs none. LDAP login, the icon fonts and the web interface have their
own steps above.

The server loads every directory in `plugins/`. To load only the plugins in the plan,
pass the `--plugins` list that the installer prints to `server.py`.

### Installation diagnostics

Run the installation doctor before starting the server or when troubleshooting, from
the Caldera directory:

```Bash
python3 -B -m app.utility.doctor
python3 -B -m app.utility.doctor -E default --json
```

The doctor checks the platform, Python and its packages, the plugins, the configuration,
the built web interface, Go, Node.js and npm, and access to the `conf` and `data`
directories. It only reads, and keeps credentials out of its output.

`-E` selects `conf/<environment>.yml`. The default is `local`, or `default` before the
first server start. `--json` prints the report as JSON.

Each result is `PASS`, `WARN` or `FAIL`, with a suggested action. `WARN` names a feature
that needs a package or a program. `FAIL` names a part to repair. The exit code is **0**
when no check fails, **1** when a check fails, and **2** for invalid command arguments.

### Validate a main configuration

Check a main server configuration before starting Caldera:

```Bash
python3 -B -m app.utility.config_validator
python3 -B -m app.utility.config_validator conf/default.yml --json
```

The validator reads `conf/local.yml` or the file you name. It checks the YAML syntax, the
required fields and the type of each main setting, and prints file, line, column, field
and a suggested fix, with credentials left out. Write numbers without quotes, as in
`port: 8888`. The exit code is **0** for a valid file, **1** for a problem, and **2** for
invalid command arguments.

### Support diagnostic bundle

Preview a support report as JSON, then create a new ZIP when ready:

```Bash
python3 -B -m app.utility.support_bundle -E local
python3 -B -m app.utility.support_bundle -E local --output support-bundle.zip
python3 -B -m app.utility.support_bundle --log logs/server.log --output support-with-log-summary.zip
```

The report holds the versions of the system, Python, Caldera and its packages, the main
numeric settings, the names of enabled Caldera plugins, access to the directories, and
counts of severities and failure types in up to five logs that you name.
Credentials, log lines, file paths, host names, user names, operation data and payloads
stay out of it. The report stays on your computer and the ZIP is unencrypted: review
the preview before sharing.

### Update an installation

1. Agents that use the SSH tunnel leave it while the server is away, and then contact the address of the server directly. To prevent this, kill them on the agents page first, and wait until each has made contact once more (at most its longest sleep time). Then stop the server with Ctrl+C and keep the whole old folder, here `../caldera-old`: it is your way back. In the parent folder, copy it there: `mkdir caldera-old && cp -Rp caldera/. caldera-old`, with the name of your folder for `caldera`. If this says that `caldera-old` exists, rename that one first and run it again, so that step 5 brings back your present data.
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
   For the development version, run `git checkout master` and `git pull` in place of the second and third line. The first line sets your changes aside, and the last one updates the plugins.
1. Check the plugins. Git clone: every line of `git submodule status` starts with a space; if one starts with `+` or `-`, run the last command of step 3 again. Source package: this prints the plugins that are still to be fetched, see [Get a release](#get-a-release):
   ```Bash
   grep -v '^#' plugin-revisions.txt | while read -r dir commit url; do git -C "$dir" rev-parse HEAD | grep -q "$commit" || echo "$dir"; done
   ```
1. In the new version, run `cp -Rp ../caldera-old/conf ../caldera-old/data .` to bring back your accounts, settings (`conf/default.yml` if you start with `--insecure`) and data. Then copy the files from step 2 that you changed yourself.
1. Repeat [Install and start](#install-and-start) in your virtual environment, with `--build`. Leave out `--insecure` if your accounts are in `conf/local.yml`. After the packages and before the server, run the [doctor](#installation-diagnostics):
   ```Bash
   python3 -B -m app.utility.doctor
   ```
   Correct what a `[FAIL]` line names; `--build` corrects the one of `web-ui`. Install the packages that a `[WARN]` line names for fieldmanual, training or debrief; `svglib` is optional.

   The release notes list the further steps of a version.

Both parts of the last step are needed:

* **The packages.** With those of 5.3.0, the server stops at once and names them. When AsyncSSH is too old, the log says `Error starting SSH server` and the SSH tunnel is closed. After about 45 seconds, the agents that use the tunnel then contact the address of the server directly, in plain HTTP if it starts with `http://`.
* **`--build`.** It makes the web interface of the new version.

Agents that use the SSH tunnel also leave it after three failed contacts, for example while the server is away for an update. Start them again to bring them back to the tunnel.

At each start, an `ERROR` line names the Caldera plugins, Python packages and built web pages that need an update, and says how to update them.

## Docker Installation

Local build: [get a release](#get-a-release) and fetch its plugins as described above (or, for development, make a recursive clone). Then run this in its top directory:
```sh
docker build --build-arg VARIANT=full -t caldera .
docker run -it -p 8888:8888 caldera
```

Adjust the port forwarding (`-p`) and build args (`--build-arg`) as desired to make ports accessible or change the Caldera variant. The ports that you expose depend on which contacts you plan on using (see `Dockerfile` and `docker-compose.yml` for reference).

To gracefully terminate your docker container, do the following:
```sh
# Find the container ID for your docker container running Caldera
docker ps

# Stop the container
docker stop <container ID>
```

There are two variants available, *full* and *slim*. The *slim* variant doesn't include files necessary for the `emu` and `atomic` plugins, which will be downloaded on-demand if the plugins are ever enabled. The *full* variant is suitable for operation in environments without an internet connection, apart from the `emu` payloads described below.

The `emu` plugin's emulation plans use third-party tools that its `download_payloads.sh` script fetches. Some of their licenses do not allow redistribution, so images leave them out by default. To include them in an image for your own use, add `--build-arg EMU_PAYLOADS=true` to `docker build`, and do not redistribute that image. You can also run the script in a running container: `docker exec <container ID> sh -c 'cd plugins/emu && ./download_payloads.sh'`.

Two packages that are licensed under the LGPL 3.0 are installed separately: `ldap3` for LDAP login, and `svglib` for the graphs in the PDF reports of the debrief plugin. To use them with Docker, build your own image on top of the Caldera image you built. Save the following as `Dockerfile.extended`, keeping only the lines you need:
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
The `FROM` line names the image built above (`caldera`).

**Docker Container Notes**
- The Caldera container will automatically generate keys/usernames/password on first start and show the login passwords and API keys once, in its output (`docker logs <container ID>`). The configuration file holds only their hashes.
- If you wish to override the default configuration or avoid automatically generated keys/passwords, consider bind-mounting your own configuration file with the `-v <your_path>/conf.yml:/usr/src/app/conf/local.yml` flag.
- Data stored by Caldera is ephemeral by default. If you wish to make it persistent, use docker volumes and/or bind mounts (`-v <path_to_your_data_or_volume_name>:/usr/src/app/data/`). Ensure that the directory structure is the same as in the `data/` directory on GitHub, as Caldera will refuse to create these sub-directories if they are missing. Lastly, make sure that the configuration file is also made persistent to prevent issues with encryption keys.
- The `builder` plugin runs on a host with Docker.
- If you wish to modify data used by the `atomic` plugin, clone the `Atomic Red Team` repository outside the container, delete the `.git` folder of the clone, apply your modifications and bind-mount it (`-v`) to `/usr/src/app/plugins/atomic/data/atomic-red-team` within the container. With the `.git` folder in place, the import updates the clone to the latest commit on GitHub and replaces your modifications.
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

Every new agent first runs the "Bootstrap Abilities" of the agent settings (agents page, Configuration). By default this is "Avoid logs" of the stockpile plugin: on Linux and MacOS it empties the `~/.bash_history` of the user who runs the agent, and nothing brings it back. To keep that file, remove the ability there before you start an agent.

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
