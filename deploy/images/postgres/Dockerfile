# Postgres of docker-compose.prod.yml (and its replica): pgvector's image with Debian's security updates applied,
# which the published image can lack for weeks. Dependabot bumps the pinned digest; CI builds and scans it.
FROM pgvector/pgvector:1.0.0-pg17-trixie@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061

RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
