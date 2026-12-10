# The pinned 4.18.2 Alpine image does not ship sqlite-libs required by rate limiting.
FROM ghcr.io/schemathesis/schemathesis:4.18.2@sha256:9459b9f668a009cef80710607bea5eb751c0446c60e83f7a812c180315720c18

USER root
RUN apk update \
    && apk add --no-cache sqlite-libs=3.48.0-r4 \
    && python -c 'import sqlite3; print(sqlite3.sqlite_version)' \
    && rm -rf /var/cache/apk/* /tmp/*

USER 1000:1000
