[![Release](https://img.shields.io/badge/dynamic/json?color=blue&label=Release&query=tag_name&url=https%3A%2F%2Fapi.github.com%2Frepos%2Fapache%2Fcaldera%2Freleases%2Flatest)](https://github.com/apache/caldera/releases/latest)
[![Testing Status](https://github.com/apache/caldera/actions/workflows/quality.yml/badge.svg?branch=master)](https://github.com/apache/caldera/actions/workflows/quality.yml?query=branch%3Amaster)
[![Security Status](https://github.com/apache/caldera/actions/workflows/security.yml/badge.svg?branch=master)](https://github.com/apache/caldera/actions/workflows/security.yml?query=branch%3Amaster)
[![codecov](https://codecov.io/gh/apache/caldera/branch/master/graph/badge.svg)](https://codecov.io/gh/apache/caldera)
[![Documentation Status](https://readthedocs.org/projects/caldera/badge/?version=stable)](http://caldera.readthedocs.io/?badge=stable)

# Apache Caldera (Incubating)

Apache Caldera (Incubating) is a cyber security platform designed to easily automate adversary emulation, assist manual red-teams, and automate incident response.

It is built on the [MITRE ATT&CK™ framework](https://attack.mitre.org/) and was originally developed at MITRE.

The framework consists of two components:

1) **The core system**. This is the framework code, consisting of what is available in this repository. Included is
an asynchronous command-and-control (C2) server with a REST API and a web interface.
2) **Plugins**. These repositories expand the core framework capabilities and providing additional functionality. Examples include agents, reporting, collections of TTPs and more.

## Resources & Socials
* 📜 [Documentation, training, and use-cases](https://caldera.readthedocs.io/en/latest/)
* 🎬 [Tutorial Videos](https://www.youtube.com/playlist?list=PLF2bj1pw7-ZvLTjIwSaTXNLN2D2yx-wXH)
* ✍️ [Caldera's blog](https://medium.com/@apachecaldera/welcome-to-the-official-apache-caldera-blog-page-f34c2cdfef09)
* 🌐 [Homepage](https://caldera.apache.org)


## Plugins

:star: Create your own plugin! Plugin generator: **[Skeleton](https://github.com/mitre/skeleton)** :star:

### Default
These plugins are supported and maintained by the Caldera team.
- **[Access](https://github.com/mitre/access)** (red team initial access tools and techniques)
- **[Atomic](https://github.com/mitre/atomic)** (Atomic Red Team project TTPs)
- **[Builder](https://github.com/mitre/builder)** (dynamically compile payloads)
- **[Caldera for OT](https://github.com/mitre/caldera-ot)** (ICS/OT capabilities for Caldera)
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
These plugins are ready to use but are not included by default and are not maintained by the Caldera team.
- **[Arsenal](https://github.com/mitre-atlas/arsenal)** (MITRE ATLAS techniques and profiles)
- **[BountyHunter](https://github.com/fkie-cad/bountyhunter)** (The Bounty Hunter)
- **[CalTack](https://github.com/mitre/caltack.git)** (embedded ATT&CK website)
- **[SAML](https://github.com/mitre/saml)** (SAML authentication)

## Requirements

These requirements are for the computer running the core framework:

* Any Linux or MacOS
  * Python 3.11+ (with Pip3)
* Recommended hardware to run on is 8GB+ RAM and 2+ CPUs
* Recommended: [GoLang 1.24+](https://go.dev/doc/install) to dynamically compile GoLang-based agents.
* NodeJS (v16+ recommended for v5 VueJS UI)

## Installation

Note: we HIGHLY recommend installing Caldera in a Python virtual environment to avoid issues with pip packages. You can use an existing environment if you wish or create a new one from scratch:
```Bash
python3 -m venv .calderavenv
source .calderavenv/bin/activate
```

Concise installation steps:
```Bash
git clone https://github.com/apache/caldera.git --recursive
cd caldera
pip3 install -r requirements.txt
pip3 install -r plugins/debrief/requirements.txt  # the debrief plugin, enabled by default
python3 server.py --insecure --build
```

Full steps:
Start by cloning this repository recursively, passing the desired version/release in x.x.x format. This will pull in all available plugins.
```Bash
git clone https://github.com/apache/caldera.git --recursive --branch x.x.x
```

If you start from the source release archive (`apache-caldera-x.x.x-incubating-src.tar.gz`) instead of a clone, note that it holds the core framework only. The plugin directories in it are empty, and the server needs the plugins to start. The file `plugin-revisions.txt` in the archive lists the repository and the exact commit of each plugin for that release. To fetch them, run this in the top directory of the unpacked archive:
```Bash
grep -v '^#' plugin-revisions.txt | while read -r path commit url; do
    if [ ! -d "$path/.git" ]; then
        git clone "$url" "$path" || exit 1
    fi
    git -C "$path" checkout --detach "$commit" || exit 1
done
```
If a plugin cannot be fetched, the loop stops with an error. Run it again to continue: plugins that were already cloned are reused. The recursive clone of the same version gives the same plugin commits.

Next, install the PIP requirements:
```Bash
pip3 install -r requirements.txt
```

LDAP login is optional. To use it, also install the LDAP requirements, which are kept in a separate file because the `ldap3` package is licensed under the LGPL 3.0:
```Bash
pip3 install -r requirements-ldap.txt
```

Some plugins have their own `requirements.txt`. Install it for each one you enable. The debrief plugin is enabled by default and does not load without its requirements:
```Bash
pip3 install -r plugins/debrief/requirements.txt
```
This installs `svglib`, which draws the graphs in debrief's PDF reports and is licensed under the LGPL 3.0.

These commands apply to an installation on the host. The Docker images include neither `ldap3` nor `svglib`. See [Docker Installation](#docker-installation) for how to add them to an image.

Finally, start the server.
```Bash
python3 server.py --insecure --build
```

The `--build` flag automatically installs any VueJS UI dependencies, bundles the UI into a dist directory and is served by the Caldera server. You will only have to use the `--build` flag again if you add any plugins or make any changes to the UI. Once started, log into http://localhost:8888 using the default credentials red/admin. Then go into Plugins -> Training and complete the capture-the-flag style training course to learn how to use Caldera.

If you prefer to not use the new VueJS UI, revert to Caldera v4.2.0. Correspondingly, do not use the `--build` flag for earlier versions as not required.

**Additionally, please note [security recommendations](#Security) for deploying Caldera.**

### Selective Python dependency installation

To install Python dependencies for a smaller plugin set, create and activate a
virtual environment, then preview the selection from the Caldera directory:

```Bash
python3 -m venv .calderavenv
source .calderavenv/bin/activate
python3 -B -m app.utility.install_dependencies --plugins sandcat,training
python3 -B -m app.utility.install_dependencies --plugins sandcat,training --install
```

The first command prints a plan without invoking pip. `--install` requires a
virtual environment and invokes that interpreter's pip once, passing the core
and all selected plugin requirement files together. pip's exit code is returned
on installation failure. On a successful install, subsequent use of a YAML
configuration can select its enabled plugins:

```Bash
python3 -B -m app.utility.install_dependencies --config conf/local.yml
python3 -B -m app.utility.install_dependencies --config conf/local.yml --install
```

`--config` reads the `plugins` list and requires PyYAML. Explicit `--plugins` works
before dependencies are installed; `--plugins ""` selects core and Magma only.
With neither selection option, `conf/default.yml` is used. A missing or malformed
selected configuration is an error. `--json` provides a machine-readable preview
and cannot be combined with `--install`. Selection options are mutually exclusive.

Magma is included automatically, matching server behavior. Each selected plugin
must have its `hook.py` checked out. The installer reads its `requirements.txt`
without importing the hook. For the current Training and Fieldmanual pins,
which have no such manifest, it uses `requirements-training.txt` and
`requirements-fieldmanual.txt`; a plugin-owned manifest takes precedence once
available. Plugins without a requirements manifest are listed explicitly.

Use the same enabled-plugin configuration when starting the server. The server
tries to load every plugin directory by default, so pass its `--plugins` option
with the displayed list (including Magma) to restrict loading. For example, with
`conf/exercise.yml` enabling Sandcat and Training:

```Bash
python3 server.py -E exercise --plugins magma,sandcat,training
```

This command installs Python packages. The existing frontend/Go build steps and
optional LDAP installation still apply. Use a fresh virtual environment for a
minimal installation; existing packages are retained. Requirement files are
trusted installation inputs, just as when passed directly to pip.

`requirements-core.txt` excludes plugin-only dependencies. The original
`pip install -r requirements.txt` command remains the full legacy installation,
including the same pins through the core, Training and Fieldmanual files.
Docker, documentation builds and the existing dependency
audit continue using this full entrypoint. Plugin-owned manifests may declare
additional dependencies beyond this legacy set. This opt-in installer does not
change which packages the default Docker image includes.

## Docker Installation

Local build:
```sh
git clone https://github.com/apache/caldera.git --recursive
cd caldera
docker build --build-arg VARIANT=full -t caldera .
docker run -it -p 8888:8888 caldera
```

Adjust the port forwarding (`-p`) and build args (`--build-arg`) as desired to make ports accessible or change the Caldera variant. The ports that you expose depend on which contacts you plan on using (see `Dockerfile` and `docker-compose.yml` for reference).

Pre-Built Image (from GitHub Container Registry):
```sh
docker run -p 8888:8888 ghcr.io/apache/caldera:latest
```
This container may be slightly outdated, we recommend building the container yourself.

To gracefully terminate your docker container, do the following:
```sh
# Find the container ID for your docker container running Caldera
docker ps

# Stop the container
docker stop <container ID>
```

There are two variants available, *full* and *slim*. The *slim* variant doesn't include files necessary for the `emu` and `atomic` plugins, which will be downloaded on-demand if the plugins are ever enabled. The *full* variant is suitable for operation in environments without an internet connection. Slim images on GHCR are prefixed with "slim".

The Docker images of version 5.4.0 and later leave out two packages that are licensed under the LGPL 3.0: `ldap3`, which LDAP login needs, and `svglib`, which draws the graphs in the PDF reports of the debrief plugin. Without `svglib`, debrief still builds PDF reports, with a note in place of each graph. Installing those packages on the host does not add them to a container. To use these features with Docker, build your own image on top of a Caldera image and install the files you need. Both files are in the image's working directory, `/usr/src/app`. Save the following as `Dockerfile.extended`, keeping only the lines you need:
```Dockerfile
FROM ghcr.io/apache/caldera:latest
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
To extend an image that you built locally, use its name in the `FROM` line, for example `FROM caldera`.

**Docker Container Notes**
- The Caldera container will automatically generate keys/usernames/password on first start.
- If you wish to override the default configuration or avoid automatically generated keys/passwords, consider bind-mounting your own configuration file with the `-v <your_path>/conf.yml:/usr/src/app/conf/local.yml` flag.
- Data stored by Caldera is ephemeral by default. If you wish to make it persistent, use docker volumes and/or bind mounts (`-v <path_to_your_data_or_volume_name>:/usr/src/app/data/`). Ensure that the directory structure is the same as in the `data/` directory on GitHub, as Caldera will refuse to create these sub-directories if they are missing. Lastly, make sure that the configuration file is also made persistent to prevent issues with encryption keys.
- The `builder` plugin will not work within Docker.
- If you wish to modify data used by the `atomic` plugin, clone the `Atomic Red Team` repository outside the container, apply your modifications and bind-mount it (`-v`) to `/usr/src/app/plugins/atomic/data/atomic-red-team` within the container.
- If you wish to modify data used by `emu`, clone the `adversary_emulation_library` repository locally and bind-mount it (`-v`) to `/usr/src/app/plugins/emu/data/adversary-emulation-plans`.

**Additionally, please note [security recommendations](#Security) for deploying Caldera.**

### User Interface Development

If you'll be developing the UI, there are a few more additional installation steps.

**Requirements**  
* NodeJS (v16+ recommended)

**Setup**

1. Add the Magma submodule if you haven't already: `git submodule add https://github.com/mitre/magma`
1. Install NodeJS dependencies: `cd plugins/magma && npm install && cd ..`
1. Start the Caldera server with an additional flag: `python3 server.py --uidev localhost`

Your Caldera server is available at http://localhost:8888 as usual, but there will now be a hot-reloading development server for the VueJS front-end available at http://localhost:3000. Both logs from the server and the front-end will display in the terminal you launched the server from.

## Security

The Caldera team highly reccommends standing up the Caldera server on a secure environment/network, and not exposing it to the internet. The Caldera server does not have a hardened and thoroughly pentested web application interface, but only basic authentication and security features. Both MITRE and MITRE's US Government sponsors nearly exclusively only use Caldera on secure environments and do not rely on Caldera's own security protocols for proper cyber security.

### Vulnerability Disclosures

To report a security issue, see [SECURITY.md](SECURITY.md). Apache Caldera follows the [Apache Software Foundation security process](https://www.apache.org/security/). Please do not report security issues in public GitHub issues.

#### Recent Vulnerability Disclosures

`🚨Security Notice🚨`: (17 Feb 2025 10:00 EST) Please pull v5.1.0+ for a recent security patch for [CVE-2025-27364](https://www.cve.org/CVERecord?id=CVE-2025-27364). Please update your Caldera instance, especially if you host Caldera on a publicly accessible network. [Vulnerability walkthrough.](https://medium.com/@apachecaldera/mitre-caldera-security-advisory-remote-code-execution-cve-2025-27364-5f679e2e2a0e)

## Contributing

Refer to our [contributor documentation](CONTRIBUTING.md).

## Disclaimer

Apache Caldera (incubating) is an effort undergoing incubation at The Apache Software Foundation (ASF), sponsored by the Apache Incubator. Incubation is required of all newly accepted projects until a further review indicates that the infrastructure, communications, and decision-making process have stabilized in a manner consistent with other successful ASF projects. While incubation status is not necessarily a reflection of the completeness or stability of the code, it does indicate that the project has yet to be fully endorsed by the ASF.

See the [DISCLAIMER-WIP](DISCLAIMER-WIP) file for the full disclaimer and the list of known issues.
