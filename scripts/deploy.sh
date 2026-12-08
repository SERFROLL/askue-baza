#!/bin/sh
# Обновление системы на виртуалке с Mac (с 08.12.2026; прежний deploy.ps1 — для ПК 3S-WS03 на Windows).
#   sh scripts/deploy.sh
# Нужно: Mac в сети базы (Wi-Fi или кабель 192.168.105.x) и в ~/.ssh/config хост askue-vm
# (192.168.107.10, admin3s, ключ askue_ed25519, ProxyCommand ~/.ssh/askue-lan.sh — обход VPN Happ).
# Код уходит на виртуалку напрямую (git push в её рабочую копию), GitHub виртуалке не нужен.
set -e
cd "$(dirname "$0")/.."
export GIT_SSH_COMMAND="ssh -i $HOME/.ssh/askue_ed25519 -o IdentitiesOnly=yes"
git push origin main
git push vm main
ssh askue-vm 'cd ~/askue-baza && docker compose up -d --build --quiet-pull && docker compose ps'
