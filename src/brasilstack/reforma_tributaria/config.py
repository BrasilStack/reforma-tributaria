"""Configuração do gateway, lida de variáveis de ambiente."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    calculadora_url: str = "http://localhost:8080/api/calculadora"
    arquivo_chaves: Path = Path("dados-locais/chaves.json")
    arquivo_aliquotas: Path | None = None
    banco_auditoria: Path = Path("dados-locais/auditoria.db")
    timeout_segundos: float = 30.0

    @classmethod
    def do_ambiente(cls) -> "Config":
        aliquotas = os.environ.get("BRASILSTACK_ARQUIVO_ALIQUOTAS")
        return cls(
            calculadora_url=os.environ.get("BRASILSTACK_CALCULADORA_URL", cls.calculadora_url).rstrip("/"),
            arquivo_chaves=Path(os.environ.get("BRASILSTACK_ARQUIVO_CHAVES", cls.arquivo_chaves)),
            arquivo_aliquotas=Path(aliquotas) if aliquotas else None,
            banco_auditoria=Path(os.environ.get("BRASILSTACK_BANCO_AUDITORIA", cls.banco_auditoria)),
            timeout_segundos=float(os.environ.get("BRASILSTACK_TIMEOUT_SEGUNDOS", cls.timeout_segundos)),
        )
