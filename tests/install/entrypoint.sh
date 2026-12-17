#!/usr/bin/env bash
# Start of an install-test container: serve the agent package that /srv/www points at,
# over http on 127.0.0.1:8000 and https on 127.0.0.1:443 (the throwaway CA in /srv/tls).
# /agent/release answers only with the test token (serve.py), like the real server.
# The tests switch packages by pointing /srv/www at another directory in /pkgs.
set -eu

ln -sfn /pkgs/current /srv/www
python3 /usr/local/lib/installtest/serve.py /srv/www 8000 &
python3 /usr/local/lib/installtest/serve.py /srv/www 443 /srv/tls/server.crt /srv/tls/server.key &
# The stand-in for PyPI (see the Dockerfile): https://pypi.org is 127.0.0.2 in here.
echo "127.0.0.2 pypi.org" >>/etc/hosts
python3 /usr/local/lib/installtest/serve.py /srv/pypi 127.0.0.2:443 \
  /srv/pypi-tls/server.crt /srv/pypi-tls/server.key &
# The stand-in for GitHub's release downloads: https://github.com is 127.0.0.3 in here. The
# tests publish a release's .sha256 by writing it under /srv/github.
echo "127.0.0.3 github.com" >>/etc/hosts
python3 /usr/local/lib/installtest/serve.py /srv/github 127.0.0.3:443 \
  /srv/pypi-tls/server.crt /srv/pypi-tls/server.key &
exec sleep infinity
