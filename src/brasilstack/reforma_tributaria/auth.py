"""Chaves de API por empresa.

O arquivo guarda só o hash SHA-256 de cada chave; a chave em si é mostrada
uma única vez, ao ser criada.

    brasilstack-chaves nova "Empresa Exemplo Ltda"
    brasilstack-chaves listar
    brasilstack-chaves revogar <id>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

PREFIXO = "mt_"


def _hash(chave: str) -> str:
    return hashlib.sha256(chave.encode()).hexdigest()


class RegistroChaves:
    def __init__(self, caminho: Path):
        self.caminho = Path(caminho)

    def _ler(self) -> dict:
        if not self.caminho.exists():
            return {"chaves": {}}
        return json.loads(self.caminho.read_text("utf-8"))

    def _gravar(self, dados: dict) -> None:
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        fd, temporario = tempfile.mkstemp(dir=self.caminho.parent, prefix=".chaves-")
        with os.fdopen(fd, "w", encoding="utf-8") as arquivo:
            json.dump(dados, arquivo, ensure_ascii=False, indent=2)
        os.chmod(temporario, 0o600)
        os.replace(temporario, self.caminho)

    def autenticar(self, chave: str | None) -> str | None:
        """Devolve o nome da empresa dona da chave, ou None."""
        if not chave or not chave.startswith(PREFIXO):
            return None
        registro = self._ler()["chaves"].get(_hash(chave))
        if registro and registro.get("ativa", True):
            return registro["empresa"]
        return None

    def nova(self, empresa: str) -> tuple[str, str]:
        chave = PREFIXO + secrets.token_urlsafe(32)
        digest = _hash(chave)
        dados = self._ler()
        dados["chaves"][digest] = {
            "empresa": empresa,
            "ativa": True,
            "criada_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self._gravar(dados)
        return digest[:12], chave

    def listar(self) -> list[dict]:
        return [{"id": h[:12], **dados} for h, dados in self._ler()["chaves"].items()]

    def revogar(self, identificador: str) -> bool:
        dados = self._ler()
        alvos = [h for h in dados["chaves"] if h.startswith(identificador)]
        if len(alvos) != 1:
            return False
        dados["chaves"][alvos[0]]["ativa"] = False
        self._gravar(dados)
        return True


def main(argv: list[str] | None = None) -> int:
    from .config import Config

    parser = argparse.ArgumentParser(prog="brasilstack-chaves", description="Gerencia chaves de API das empresas.")
    parser.add_argument("--arquivo", type=Path, default=None, help="arquivo de chaves (padrão: BRASILSTACK_ARQUIVO_CHAVES)")
    sub = parser.add_subparsers(dest="comando", required=True)
    sub.add_parser("nova").add_argument("empresa")
    sub.add_parser("listar")
    sub.add_parser("revogar").add_argument("id")
    args = parser.parse_args(argv)

    registro = RegistroChaves(args.arquivo or Config.do_ambiente().arquivo_chaves)
    if args.comando == "nova":
        identificador, chave = registro.nova(args.empresa)
        print(f"id: {identificador}\nchave: {chave}\nGuarde a chave agora: ela não será mostrada de novo.")
    elif args.comando == "listar":
        for item in registro.listar():
            estado = "ativa" if item.get("ativa", True) else "revogada"
            print(f"{item['id']}  {estado:8}  {item['criada_em']}  {item['empresa']}")
    elif args.comando == "revogar":
        if not registro.revogar(args.id):
            print("Nenhuma chave (ou mais de uma) corresponde a esse id.", file=sys.stderr)
            return 1
        print("Chave revogada.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
