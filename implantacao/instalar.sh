#!/usr/bin/env bash
# Instala ou atualiza o servidor do detector numa VPS com Ubuntu ou Debian.
# Rode como root, de dentro da pasta descompactada do pacote:
#
#   sudo bash implantacao/instalar.sh detector.exemplo.com.br
#
# Aceita mais de um nome, todos servidos com HTTPS; o primeiro e o principal:
#
#   sudo bash implantacao/instalar.sh detector.exemplo.com.br www.detector.exemplo.com.br 203-0-113-9.sslip.io
#
# Pode ser rodado de novo para atualizar o codigo: o banco, os logs, o cadastro e
# o segredos.py que ja estao na VPS nao sao tocados.
set -euo pipefail

DOMINIO="${1:?Uso: sudo bash implantacao/instalar.sh <dominio> [outros nomes]   (ex.: detector.exemplo.com.br ou 203-0-113-9.sslip.io)}"
# Todos os nomes, separados por virgula, como o Caddy aceita no inicio do bloco.
NOMES="$(printf '%s, ' "$@")"
NOMES="${NOMES%, }"
DESTINO=/opt/detector
AQUI="$(cd "$(dirname "$0")/.." && pwd)"

[ "$(id -u)" -eq 0 ] || { echo "Rode como root (sudo)."; exit 1; }
[ -f "$AQUI/gateway/servidor.py" ] || { echo "Nao achei gateway/servidor.py em $AQUI."; exit 1; }

echo "== Pacotes do sistema"
apt-get update
apt-get install -y python3 python3-venv caddy

echo "== Usuario e pastas"
id detector >/dev/null 2>&1 || useradd --system --home "$DESTINO" --shell /usr/sbin/nologin detector
install -d -o detector -g detector -m 750 "$DESTINO" "$DESTINO/gateway"

echo "== Codigo"
# So codigo: o segredos.py, o banco e o cadastro nao vem no pacote.
install -o detector -g detector -m 640 "$AQUI"/gateway/*.py "$AQUI"/gateway/*.html "$AQUI"/gateway/requirements.txt "$DESTINO/gateway/"

echo "== Bibliotecas do Python"
[ -x "$DESTINO/venv/bin/python" ] || python3 -m venv "$DESTINO/venv"
"$DESTINO/venv/bin/pip" install --quiet --upgrade pip
"$DESTINO/venv/bin/pip" install --quiet -r "$DESTINO/gateway/requirements.txt"
chown -R detector:detector "$DESTINO"

echo "== Servico e HTTPS"
install -m 644 "$AQUI/implantacao/detector-servidor.service" /etc/systemd/system/detector-servidor.service
sed "s/^DOMINIO /$NOMES /" "$AQUI/implantacao/Caddyfile" > /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable detector-servidor >/dev/null
systemctl enable --now caddy >/dev/null
systemctl reload caddy

if [ -f "$DESTINO/gateway/segredos.py" ]; then
    chmod 600 "$DESTINO/gateway/segredos.py"
    systemctl restart detector-servidor
    sleep 2
    systemctl --no-pager --lines=5 status detector-servidor || true
    echo
    echo "Atualizado. Painel em https://$DOMINIO"
else
    cat <<FIM

Instalado. Falta configurar, uma vez:

  1. Senha do painel e chaves:
       sudo -u detector $DESTINO/venv/bin/python $DESTINO/gateway/servidor.py --configurar
  2. Token do bot do Telegram: acrescente a linha  TOKEN = "..."  em
       sudo -u detector nano $DESTINO/gateway/segredos.py
  3. Ligar:
       sudo chmod 600 $DESTINO/gateway/segredos.py
       sudo systemctl restart detector-servidor
  4. Copie o TOKEN_PONTE desse arquivo para o gateway/segredos.py do computador da casa.

Depois, o painel fica em https://$DOMINIO
FIM
fi
