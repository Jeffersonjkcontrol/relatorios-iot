#!/usr/bin/env bash
# ================================================================
# Troca o endereço do Nexus Industrial na rede da fábrica.
#
# O endereço http://<nome>.local é o nome do mini PC, anunciado na
# rede pelo avahi-daemon (mDNS). Este script:
#   1. troca o nome do mini PC para NOME (padrão: nexus-industrial)
#   2. mantém o nome antigo respondendo como apelido — favoritos, TVs e
#      o QR code das etiquetas de lote já impressas continuam abrindo
#   3. reinicia o avahi e confere os nomes
#
# Não mexe no app, nos dados, na porta nem no NetBird.
# Pode rodar de novo sem problema.
#
# USO no mini PC:
#   curl -fsSL https://raw.githubusercontent.com/Jeffersonjkcontrol/relatorios-iot/main/deploy/linux/renomear_endereco.sh | sudo bash
# Outro nome:
#   curl -fsSL .../renomear_endereco.sh | sudo NOME=nexus-cliente bash
# Sem manter o nome antigo:
#   curl -fsSL .../renomear_endereco.sh | sudo SEM_APELIDO=1 bash
# ================================================================
set -euo pipefail

NOME="${NOME:-nexus-industrial}"
ANTIGO="$(hostnamectl --static 2>/dev/null || hostname)"
SEM_APELIDO="${SEM_APELIDO:-0}"
SERVICO="nexus-apelido-mdns"
CONF="/etc/default/$SERVICO"

log()  { echo -e "\n\033[1;34m[*]\033[0m $*"; }
ok()   { echo -e "\033[1;32m[OK]\033[0m $*"; }
warn() { echo -e "\033[1;33m[!]\033[0m $*"; }
err()  { echo -e "\033[1;31m[X]\033[0m $*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || err "Execute com sudo"
NOME="$(echo "$NOME" | tr 'A-Z' 'a-z')"
[[ "$NOME" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] \
  || err "Nome inválido: '$NOME'. Use letras minúsculas, números e hífen (sem acento, sem ponto)."

# ----------------------------------------------------------------
log "Conferindo o avahi (anuncia o nome na rede)"
FALTA=""
command -v avahi-daemon  &>/dev/null || FALTA="$FALTA avahi-daemon"
command -v avahi-publish &>/dev/null || FALTA="$FALTA avahi-utils"
if [[ -n "$FALTA" ]]; then
  apt-get update -qq
  # shellcheck disable=SC2086
  apt-get install -y -qq $FALTA
fi
systemctl enable --now avahi-daemon >/dev/null 2>&1 || true
ok "avahi pronto"

# ----------------------------------------------------------------
if [[ "$ANTIGO" == "$NOME" ]]; then
  ok "O mini PC já se chama $NOME"
else
  log "Trocando o nome do mini PC: $ANTIGO -> $NOME"
  # /etc/hosts antes do hostnamectl, para o sudo não reclamar do nome novo
  if grep -q "^127\.0\.1\.1" /etc/hosts; then
    sed -i "s|^127\.0\.1\.1.*|127.0.1.1 $NOME|" /etc/hosts
  else
    echo "127.0.1.1 $NOME" >> /etc/hosts
  fi
  hostnamectl set-hostname "$NOME"
  # avahi com nome fixo na configuração ignoraria o nome do mini PC
  sed -i "s|^host-name=.*|host-name=$NOME|" /etc/avahi/avahi-daemon.conf 2>/dev/null || true
  # Ubuntu com cloud-init pode devolver o nome antigo no próximo boot
  if [[ -d /etc/cloud/cloud.cfg.d ]]; then
    echo "preserve_hostname: true" > /etc/cloud/cloud.cfg.d/99-nexus-hostname.cfg
  fi
  ok "Nome do mini PC: $(hostnamectl --static)"
fi

# ----------------------------------------------------------------
# Apelidos: nomes antigos que continuam respondendo na rede
APELIDOS=""
[[ -f "$CONF" ]] && APELIDOS="$(sed -n 's/^APELIDOS="\(.*\)"$/\1/p' "$CONF")"
if [[ "$SEM_APELIDO" == "1" ]]; then
  APELIDOS=""
elif [[ "$ANTIGO" != "$NOME" && -n "$ANTIGO" ]]; then
  APELIDOS="$APELIDOS $ANTIGO"
fi
# tira repetidos e o próprio nome novo
LIMPOS=""
for a in $APELIDOS; do
  if [[ "$a" != "$NOME" && " $LIMPOS " != *" $a "* ]]; then LIMPOS="$LIMPOS $a"; fi
done
APELIDOS="${LIMPOS# }"

if [[ -z "$APELIDOS" ]]; then
  if [[ -f "/etc/systemd/system/$SERVICO.service" ]]; then
    systemctl disable --now "$SERVICO.service" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$SERVICO.service" "$CONF"
    systemctl daemon-reload
    ok "Nomes antigos removidos"
  fi
else
  log "Mantendo o nome antigo na rede: $(for a in $APELIDOS; do printf '%s.local ' "$a"; done)"
  echo "APELIDOS=\"$APELIDOS\"" > "$CONF"

  cat > "/usr/local/bin/$SERVICO" <<'PUB'
#!/bin/sh
# Anuncia na rede (mDNS) os apelidos de /etc/default/nexus-apelido-mdns,
# apontando para o IP atual do mini PC. Republica se o IP mudar.
. /etc/default/nexus-apelido-mdns

ip_lan() {
  IFACE=$(sed -n 's/^allow-interfaces=\([^,]*\).*/\1/p' /etc/avahi/avahi-daemon.conf 2>/dev/null | head -1)
  if [ -n "$IFACE" ]; then
    ip -4 -o addr show dev "$IFACE" 2>/dev/null | awk '{split($4, a, "/"); print a[1]; exit}'
  else
    ip -4 -o addr show scope global | awk '$2 !~ /^(docker|br-|veth|wt|tailscale)/ {split($4, a, "/"); print a[1]; exit}'
  fi
}

while true; do
  IP=$(ip_lan)
  if [ -z "$IP" ]; then sleep 30; continue; fi
  PIDS=""
  for A in $APELIDOS; do
    avahi-publish -a -R "$A.local" "$IP" &
    PIDS="$PIDS $!"
  done
  while [ "$(ip_lan)" = "$IP" ]; do
    VIVOS=1
    for P in $PIDS; do kill -0 "$P" 2>/dev/null || VIVOS=0; done
    [ "$VIVOS" = 1 ] || break
    sleep 60
  done
  kill $PIDS 2>/dev/null
  wait 2>/dev/null
  sleep 5
done
PUB
  chmod +x "/usr/local/bin/$SERVICO"

  cat > "/etc/systemd/system/$SERVICO.service" <<UNIT
[Unit]
Description=Nexus Industrial - nome antigo na rede (mDNS)
After=avahi-daemon.service network-online.target
Wants=network-online.target
Requires=avahi-daemon.service
PartOf=avahi-daemon.service

[Service]
ExecStart=/usr/local/bin/$SERVICO
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable "$SERVICO.service" >/dev/null 2>&1
fi

# ----------------------------------------------------------------
log "Reiniciando o avahi"
systemctl restart avahi-daemon
[[ -n "$APELIDOS" ]] && systemctl restart "$SERVICO.service"
sleep 4

log "Conferindo os nomes na rede"
FALHOU=0
for n in "$NOME" $APELIDOS; do
  if R=$(avahi-resolve -4 -n "$n.local" 2>/dev/null) && [[ -n "$R" ]]; then
    ok "http://$n.local -> $(echo "$R" | awk '{print $2}')"
  else
    warn "$n.local ainda não respondeu (pode levar alguns segundos)"
    FALHOU=1
  fi
done

# ----------------------------------------------------------------
PORTA=""
if [[ -f /opt/relatorios-iot/docker-compose.yml ]]; then
  PORTA=$(grep -oE '"?[0-9]+:8000"?' /opt/relatorios-iot/docker-compose.yml | head -1 | tr -d '"' | cut -d: -f1 || true)
fi
SUFIXO=""
[[ -n "$PORTA" && "$PORTA" != "80" ]] && SUFIXO=":$PORTA"

echo
echo "================================================================"
ok "Endereço do Nexus Industrial na rede da fábrica:"
echo "      http://$NOME.local$SUFIXO"
for a in $APELIDOS; do
  echo "      (o antigo http://$a.local$SUFIXO continua abrindo)"
done
echo "================================================================"
if command -v netbird &>/dev/null; then
  FQDN=$(netbird status 2>/dev/null | awk '/^FQDN:/ {print $2}' || true)
  [[ -n "$FQDN" ]] && echo "  Acesso remoto (NetBird) continua: http://$FQDN$SUFIXO"
fi
echo "  Ao reconectar por SSH na rede local, use: ssh ${SUDO_USER:-usuario}@$NOME.local"
[[ "$FALHOU" == "1" ]] && warn "Se algum nome não responder em 1 minuto: sudo systemctl restart avahi-daemon"
exit 0
