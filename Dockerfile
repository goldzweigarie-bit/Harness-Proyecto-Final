# Milestone 8: the harness itself in a container, so the only requirement is Docker.
# The agent never runs here: its commands run in the sandbox (sandbox/Dockerfile).
# This container only needs the Docker CLI to start those sandboxes; compose.yaml lends it
# the host's Docker socket, so they start next to it (siblings), not inside it.
FROM python:3.12-slim

COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /app
COPY harness/ harness/
COPY tasks/ tasks/
COPY data/ data/
COPY tests/ tests/
COPY pyproject.toml ./

ENTRYPOINT ["python", "-m"]
CMD ["harness.selftest"]
