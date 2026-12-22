"""Tabela de alíquotas nominais para operações a partir de 2027.

A calculadora oficial só tem alíquotas de referência cadastradas para 2026 e
exige ``aliquotasNominais`` (cbs, ibsEstadual, ibsMunicipal) em cada item a
partir de 2027. Esta tabela preenche o que o cliente não informou.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

PRIMEIRO_ANO_NOMINAL = 2027


class ErroAliquotas(ValueError):
    """Operação sem dados suficientes para definir as alíquotas."""


@dataclass
class ResultadoPreenchimento:
    operacao: dict[str, Any]
    avisos: list[str] = field(default_factory=list)
    itens_preenchidos: list[int] = field(default_factory=list)
    estimativa: bool = False


def ano_fato_gerador(operacao: dict[str, Any]) -> int:
    texto = operacao.get("dhFatoGerador") or operacao.get("dataHoraEmissao")
    if not texto:
        raise ErroAliquotas("Informe 'dhFatoGerador' (data e hora do fato gerador, ISO 8601).")
    try:
        return datetime.fromisoformat(str(texto)).year
    except ValueError as exc:
        raise ErroAliquotas(f"'dhFatoGerador' inválido: {texto!r}") from exc


class TabelaAliquotas:
    def __init__(self, dados: dict[str, Any]):
        self._anos = {int(ano): valores for ano, valores in dados.get("anos", {}).items()}
        if not self._anos:
            raise ValueError("Tabela de alíquotas sem anos cadastrados.")
        self._por_uf = {k.upper(): v for k, v in dados.get("ibsEstadual_por_uf", {}).items()}
        self._por_municipio = {str(k): v for k, v in dados.get("ibsMunicipal_por_municipio", {}).items()}
        self._seletivo = {str(k): v for k, v in dados.get("seletivo_por_ncm", {}).items()}

    @classmethod
    def carregar(cls, caminho: Path | None = None) -> "TabelaAliquotas":
        if caminho is None:
            texto = resources.files("brasilstack.reforma_tributaria").joinpath("dados/aliquotas.json").read_text("utf-8")
        else:
            texto = Path(caminho).read_text("utf-8")
        return cls(json.loads(texto))

    def _linha_do_ano(self, ano: int) -> dict[str, Any]:
        if ano in self._anos:
            return self._anos[ano]
        anteriores = [a for a in self._anos if a <= ano]
        if not anteriores:
            raise ErroAliquotas(f"Não há alíquotas cadastradas para {ano}.")
        return self._anos[max(anteriores)]  # após o último ano, vale o modelo final

    def _seletivo_para(self, ncm: str | None) -> dict[str, Any] | None:
        if not ncm:
            return None
        candidatos = [p for p in self._seletivo if ncm.startswith(p)]
        return self._seletivo[max(candidatos, key=len)] if candidatos else None

    def preencher(self, operacao: dict[str, Any]) -> ResultadoPreenchimento:
        """Devolve uma cópia da operação com as alíquotas que faltavam preenchidas."""
        resultado = ResultadoPreenchimento(operacao=copy.deepcopy(operacao))
        ano = ano_fato_gerador(operacao)
        if ano < PRIMEIRO_ANO_NOMINAL:
            return resultado

        linha = self._linha_do_ano(ano)
        uf = str(operacao.get("uf") or "").upper()
        municipio = str(operacao.get("municipio") or "")
        padrao = {
            "cbs": linha["cbs"],
            "ibsEstadual": self._por_uf.get(uf, {}).get(str(ano), linha["ibsEstadual"]),
            "ibsMunicipal": self._por_municipio.get(municipio, {}).get(str(ano), linha["ibsMunicipal"]),
        }

        for item in resultado.operacao.get("itens") or []:
            nominais = item.setdefault("aliquotasNominais", {}) or {}
            item["aliquotasNominais"] = nominais
            preencheu = False
            for chave, valor in padrao.items():
                if nominais.get(chave) is None:
                    nominais[chave] = float(valor)
                    preencheu = True
            if item.get("impostoSeletivo") and not nominais.get("impostoSeletivo"):
                seletivo = self._seletivo_para(item.get("ncm"))
                if seletivo:
                    nominais["impostoSeletivo"] = {k: float(v) for k, v in seletivo.items() if k in ("adValorem", "adRem")}
                    preencheu = True
            if preencheu:
                resultado.itens_preenchidos.append(item.get("numero"))

        if resultado.itens_preenchidos:
            resultado.estimativa = bool(linha.get("estimativa"))
            itens = ", ".join(str(n) for n in resultado.itens_preenchidos)
            aviso = f"Alíquotas nominais de {ano} preenchidas pela tabela do gateway nos itens {itens}."
            if resultado.estimativa:
                aviso += " Valores ESTIMADOS, não oficiais."
            resultado.avisos.append(aviso)
        return resultado
