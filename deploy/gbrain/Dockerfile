# The real GBrain (https://github.com/garrytan/gbrain, MIT), one release, pinned by its commit. For a new release: change both
# arguments and the image's tag in docker-compose.yml, run the exam in docs/rules/SAGE_MEMORY_RULES.md, release.
FROM oven/bun:1.4.4 AS build
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
ARG GBRAIN_VERSION=0.60.891.0
ARG GBRAIN_COMMIT=3e4e1e13c82c0102c41b9a16f426ef4ac6948a3a
WORKDIR /src
RUN git init -q . && git remote add origin https://github.com/garrytan/gbrain.git \
  && git fetch -q --depth 1 origin "$GBRAIN_COMMIT" && git checkout -q FETCH_HEAD && test "$(git rev-parse HEAD)" = "$GBRAIN_COMMIT"
RUN bun install --frozen-lockfile && bun run build && ./bin/gbrain --version | grep -F "$GBRAIN_VERSION"

FROM debian:bookworm-slim
COPY --from=build /src/bin/gbrain /usr/local/bin/gbrain
COPY start.sh /start.sh
RUN useradd --create-home --uid 1000 gbrain
USER gbrain
WORKDIR /home/gbrain
CMD ["sh", "/start.sh"]
