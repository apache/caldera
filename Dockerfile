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

# Apache Caldera (incubating) is an effort undergoing incubation at The Apache Software Foundation (ASF), sponsored by the
# Apache Incubator. Incubation is required of all newly accepted projects until a further review indicates that the
# infrastructure, communications, and decision-making process have stabilized in a manner consistent with other successful
# ASF projects. While incubation status is not necessarily a reflection of the completeness or stability of the code, it
# does indicate that the project has yet to be fully endorsed by the ASF.
#
# An image built from this file adds the plugins and third-party software downloaded at build time. Such images are not
# part of the source release, are not ASF releases, and have not been reviewed. See DISCLAIMER-WIP.

# This file uses a staged build, using a different stage to build the UI (magma)
# Build the UI. Use a Node.js LTS line (https://github.com/nodejs/release#release-schedule);
# only the built dist/ is copied into the runtime image.
FROM node:26 AS ui-build

WORKDIR /usr/src/app

ADD . .
# Build VueJS front-end
RUN (cd plugins/magma; npm install && npm run build)

# This is the runtime stage
# It containes all dependencies required by caldera
FROM debian:bookworm-slim AS runtime

# There are two variants - slim and full
# The slim variant excludes some dependencies of *emu* and *atomic* that can be downloaded on-demand if needed
# They are very large
ARG VARIANT=full
ENV VARIANT=${VARIANT}

# Display an error if variant is set incorrectly, otherwise just print information regarding which variant is in use
RUN if [ "$VARIANT" = "full" ]; then \
        echo "Building \"full\" container suitable for offline use!"; \
    elif [ "$VARIANT" = "slim" ]; then \
        echo "Building slim container - some plugins (emu, atomic) may not be available without an internet connection!"; \
    else \
        echo "Invalid Docker build-arg for VARIANT! Please provide either \"full\" or \"slim\"."; \
        exit 1; \
fi

WORKDIR /usr/src/app

# Copy in source code and compiled UI
# IMPORTANT NOTE: the .dockerignore file is very important in preventing weird issues.
# Especially if caldera was ever compiled outside of Docker - we don't want those files to interfere with this build process,
# which should be repeatable.
ADD . .
COPY --from=ui-build /usr/src/app/plugins/magma/dist /usr/src/app/plugins/magma/dist

# From https://docs.docker.com/build/building/best-practices/
# Install caldera dependencies
RUN apt-get update && \
apt-get --no-install-recommends -y install git curl unzip python3-dev python3-pip mingw-w64 zlib1g gcc && \
rm -rf /var/lib/apt/lists/*

# Install Go from the official release archive (the apt version is too out-of-date).
# The archive is checked against the SHA-256 listed for it on https://go.dev/dl/
# before it is unpacked; update the version and both checksums together.
ARG GO_VERSION=1.26.12
ARG GO_SHA256_AMD64=625e6b3f7170876645a980a9c5813c1bba8b3182ba2d06f002b8dcbb599b9f1f
ARG GO_SHA256_ARM64=f9d17b1a3568a74cf5ff519f43de64dd6b90460fb0fc875324b3df8aba991428
RUN arch="$(dpkg --print-architecture)" && \
case "$arch" in \
amd64) sum="${GO_SHA256_AMD64}" ;; \
arm64) sum="${GO_SHA256_ARM64}" ;; \
*) echo "No Go archive is listed here for ${arch}" >&2; exit 1 ;; \
esac && \
curl -fsSL "https://dl.google.com/go/go${GO_VERSION}.linux-${arch}.tar.gz" -o /tmp/go.tar.gz && \
echo "${sum}  /tmp/go.tar.gz" | sha256sum -c - && \
tar -C /usr/local -xzf /tmp/go.tar.gz && rm /tmp/go.tar.gz
ENV PATH="$PATH:/usr/local/go/bin"
RUN go version

# Fix line ending error that can be caused by cloning the project in a Windows environment
RUN cd /usr/src/app/plugins/sandcat && \
cp ./update-agents.sh ./update-agents_orig.sh && \
tr -d '\15\32' < ./update-agents_orig.sh > ./update-agents.sh

# Set timezone (default to UTC)
ARG TZ="UTC"
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && \
    echo $TZ > /etc/timezone

# Install pip requirements
RUN pip3 install --break-system-packages --no-cache-dir -r requirements.txt

# Install the fieldmanual plugin's requirements, which build the documentation
RUN pip3 install --break-system-packages --no-cache-dir --only-binary :all: -r plugins/fieldmanual/requirements.txt

# Install lxml for the debrief plugin. svglib is LGPL 3.0, so it is left out.
RUN pip3 install --break-system-packages --no-cache-dir --only-binary :all: lxml==6.2.1

# Install the training plugin's requirements. The debrief plugin needs reportlab from them too.
RUN pip3 install --break-system-packages --no-cache-dir --only-binary :all: -r plugins/training/requirements.txt

# Install the Font Awesome web fonts for the web interface (not part of the source release)
RUN python3 tools/fetch_webfonts.py

# For offline atomic (disable it by default in slim image)
# Disable atomic if this is not downloaded
RUN if [ ! -d "/usr/src/app/plugins/atomic/data/atomic-red-team" ] && [ "$VARIANT" = "full" ]; then   \
        git clone --depth 1 https://github.com/redcanaryco/atomic-red-team.git \
            /usr/src/app/plugins/atomic/data/atomic-red-team;                  \
    else \
        sed -i '/\- atomic/d' conf/default.yml; \
fi

# For offline emu
# (Emu is disabled by default, no need to disable it if slim variant is being built)
RUN if [ ! -d "/usr/src/app/plugins/emu/data/adversary-emulation-plans" ] && [ "$VARIANT" = "full" ]; then   \
        git clone --depth 1 https://github.com/center-for-threat-informed-defense/adversary_emulation_library \
            /usr/src/app/plugins/emu/data/adversary-emulation-plans;                  \
fi

# emu's download_payloads.sh fetches third-party tools, some under licenses that do not
# allow redistribution, so the image leaves them out unless EMU_PAYLOADS=true is given.
# An image built with them is for your own use only; do not redistribute it.
ARG EMU_PAYLOADS=false
RUN if [ "$EMU_PAYLOADS" = "true" ]; then \
        cd /usr/src/app/plugins/emu && ./download_payloads.sh; \
    else \
        echo "Skipping the emu payloads (build with --build-arg EMU_PAYLOADS=true to download them)"; \
fi

# The commands above (git clone) will generate *huge* .git folders - remove them
RUN (find . -type d -name ".git") | xargs rm -rf

# Install Go dependencies
RUN cd /usr/src/app/plugins/sandcat/gocat; go mod tidy && go mod download

# Update sandcat agents
RUN cd /usr/src/app/plugins/sandcat; ./update-agents.sh

# Make sure emu can always be used in container (even if not enabled right now)
RUN cd /usr/src/app/plugins/emu; \
    pip3 install --break-system-packages -r requirements.txt

STOPSIGNAL SIGINT

# Default HTTP port for web interface and agent beacons over HTTP
EXPOSE 8888

# Default HTTPS port for web interface and agent beacons over HTTPS (requires SSL plugin to be enabled)
EXPOSE 8443

# TCP and UDP contact ports
EXPOSE 7010
EXPOSE 7011/udp

# Websocket contact port
EXPOSE 7012

# Default port to listen for DNS requests for DNS tunneling C2 channel
EXPOSE 8853

# Default port to listen for SSH tunneling requests
EXPOSE 8022

# Default FTP port for FTP C2 channel
EXPOSE 2222

ENTRYPOINT ["python3", "server.py"]
