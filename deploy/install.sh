#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
test -f deploy/server.env || { echo 'Configura deploy/server.env con dominio y hosts de Odoo.'; exit 1; }
umask 077
docker compose --env-file deploy/server.env config -q
if [ ! -d .fel-secrets ]; then
  if docker volume inspect fel_data >/dev/null 2>&1; then
    echo 'Volumen existente. Restaura la clave maestra antes de continuar.'
    exit 1
  fi
  mkdir .fel-secrets
  openssl rand -base64 32 | tr '+/' '-_' > .fel-secrets/master
  openssl rand -hex 32 > .fel-secrets/bootstrap
fi
test -s .fel-secrets/master && test -s .fel-secrets/bootstrap
chown 10001:10001 .fel-secrets/master .fel-secrets/bootstrap
chmod 400 .fel-secrets/master .fel-secrets/bootstrap
docker compose --env-file deploy/server.env up -d --build --wait
docker compose --env-file deploy/server.env ps
echo 'Usa el contenido de .fel-secrets/bootstrap solo en Registrar empresa desde HTTPS.'
