# The reverse proxy of docker-compose.prod.yml: the official image with Alpine's security updates applied, which
# the published image can lack for weeks. Dependabot bumps the pinned digest; CI builds and scans it.
FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0

RUN apk upgrade --no-cache
