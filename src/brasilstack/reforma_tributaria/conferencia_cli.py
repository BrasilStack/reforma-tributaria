"""Confere em lote o IBS e a CBS informados nas notas.

    brasilstack-fiscal --extrair notas/*.xml > notas.jsonl
    BRASILSTACK_CHAVE_API=mt_... brasilstack-conferencia notas.jsonl --uf RS --municipio 4314902 --csv saida.csv

Saída 0: tudo conferido; 1: há item divergente, insuficiente ou com falha; 2: nada foi conferido.
"""

from __future__ import annotations

import argparse
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

from . import decimais
from .conferencia import AVISO, ConfiguracaoInvalida, EntradaInvalida, conferir, ler_entrada, para_csv
from .sdk import MotorTributario


def _decimal(texto: str) -> Decimal:
    try:
        return Decimal(texto)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("use número com ponto, como 0.01") from exc


def main(argv: list[str] | None = None, cliente: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(prog="brasilstack-conferencia", description="Confere IBS e CBS informados em notas.")
    parser.add_argument("entrada", type=Path, help="JSON Lines de brasilstack-fiscal --extrair")
    parser.add_argument("--uf", required=True, help="UF usada no cálculo de todo o lote")
    parser.add_argument("--municipio", required=True, help="código IBGE usado no cálculo de todo o lote")
    parser.add_argument("--tolerancia", type=_decimal, default=Decimal("0"), help="diferença em reais aceita por valor")
    parser.add_argument("--url", default="http://localhost:8000", help="endereço do gateway")
    parser.add_argument("--json", type=Path, help="arquivo do relatório completo")
    parser.add_argument("--csv", type=Path, help="arquivo do relatório para planilha")
    args = parser.parse_args(argv)
    chave = os.environ.get("BRASILSTACK_CHAVE_API")
    if not chave:
        print("Defina BRASILSTACK_CHAVE_API.", file=sys.stderr)
        return 2
    try:
        notas = ler_entrada(args.entrada.read_text("utf-8"))
        if not notas:
            raise EntradaInvalida("Nenhuma nota na entrada.")
        with MotorTributario(chave, url=args.url, cliente=cliente) as motor:
            relatorio = conferir(notas, motor, uf=args.uf.upper(), municipio=args.municipio, tolerancia=args.tolerancia)
        if args.json:
            args.json.write_text(decimais.escrever(relatorio) + "\n", "utf-8")
        if args.csv:
            args.csv.write_text(para_csv(relatorio), "utf-8-sig", newline="")
    except (EntradaInvalida, ConfiguracaoInvalida, UnicodeDecodeError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 2
    resumo = relatorio["resumo"]
    print(f"{resumo['documentos']} notas, {resumo['linhas']} linhas")
    for situacao, quantidade in resumo["situacoes"].items():
        print(f"  {situacao}: {quantidade}")
    print("Base de cálculo")
    for situacao, quantidade in resumo["bases"].items():
        print(f"  {situacao}: {quantidade}")
    print(AVISO)
    return 0 if resumo["situacoes"]["conferido"] == resumo["linhas"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
