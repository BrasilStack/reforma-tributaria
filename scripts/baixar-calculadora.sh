#!/usr/bin/env bash
# Baixa a calculadora oficial da Receita Federal no commit fixado em
# deploy/calculadora-oficial/VERSAO. Para atualizar, troque o commit nesse
# arquivo, rode este script e a suíte de regressão antes de publicar.
set -euo pipefail

raiz="$(cd "$(dirname "$0")/.." && pwd)"
destino="$raiz/vendor/calculadora-rtc-regime-regular"
commit="$(tr -d '[:space:]' < "$raiz/deploy/calculadora-oficial/VERSAO")"

if [ ! -d "$destino/.git" ]; then
  git clone https://github.com/ReceitaFederal/calculadora-rtc-regime-regular "$destino"
fi
git -C "$destino" fetch --quiet origin
git -C "$destino" checkout --quiet "$commit"
echo "Calculadora oficial em $(git -C "$destino" log -1 --format='%h (%cd)' --date=short)"
