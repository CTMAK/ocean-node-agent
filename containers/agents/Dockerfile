ARG BASE_IMAGE=node@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54
FROM ${BASE_IMAGE} AS common
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git python3 ripgrep tini tmux \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o node -g node /workspace /agent-state /agent-state/home
ENV HOME=/agent-state/home \
    XDG_CONFIG_HOME=/agent-state/home/.config \
    XDG_DATA_HOME=/agent-state/home/.local/share \
    XDG_STATE_HOME=/agent-state/home/.local/state \
    XDG_CACHE_HOME=/agent-state/cache \
    DISABLE_AUTOUPDATER=1 \
    DISABLE_UPDATES=1 \
    OPENCODE_DISABLE_AUTOUPDATE=true
COPY versions.json install.py /opt/ocean-images/
COPY entrypoint.sh /usr/local/bin/ocean-agent
WORKDIR /workspace
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/ocean-agent"]
CMD ["--help"]
USER node

FROM common AS codex
USER root
RUN python3 /opt/ocean-images/install.py codex
RUN apt-get update \
    && apt-get install -y --no-install-recommends procps \
    && rm -rf /var/lib/apt/lists/*
ENV OCEAN_AGENT=codex
LABEL io.ocean.component="agent-image" io.ocean.agent="codex" io.ocean.agent.version="0.169.0"
USER node

FROM common AS claude
USER root
RUN python3 /opt/ocean-images/install.py claude
RUN apt-get update \
    && apt-get install -y --no-install-recommends procps \
    && rm -rf /var/lib/apt/lists/*
ENV OCEAN_AGENT=claude
LABEL io.ocean.component="agent-image" io.ocean.agent="claude" io.ocean.agent.version="2.1.325"
USER node

FROM common AS opencode
USER root
RUN python3 /opt/ocean-images/install.py opencode
RUN apt-get update \
    && apt-get install -y --no-install-recommends procps \
    && rm -rf /var/lib/apt/lists/*
ENV OCEAN_AGENT=opencode
LABEL io.ocean.component="agent-image" io.ocean.agent="opencode" io.ocean.agent.version="1.19.5"
USER node
