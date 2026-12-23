"""Tabela de alíquotas nominais para operações a partir de 2027.

A calculadora oficial só tem alíquotas de referência cadastradas para 2026 e
exige ``aliquotasNominais`` (cbs, ibsEstadual, ibsMunicipal) em cada item a
partir de 2027. Esta tabela preenche o que o cliente não informou, somente com
alíquotas cadastradas para o próprio ano. Estimativas exigem opção explícita.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from importlib import resources
from pathlib import Path
from typing import Any

PRIMEIRO_ANO_NOMINAL = 2027

# Início do cClassTrib de regimes com alíquota própria. A calculadora oficial aplica a alíquota
# recebida mesmo nesses casos, então preencher com a padrão daria um valor errado sem erro algum.
REGIMES_COM_ALIQUOTA_PROPRIA = {
    "010": "serviços financeiros (LC 214/2025, arts. 189 e 233)",
    "221": "regimes opcionais de bens imóveis (LC 214/2025, arts. 485 a 487)",
    "620": "combustíveis do regime monofásico (LC 214/2025, arts. 172 a 180)",
}


def regime_com_aliquota_propria(classificacao: Any) -> str | None:
    return REGIMES_COM_ALIQUOTA_PROPRIA.get(str(classificacao or "")[:3])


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


def _decimal(valor: Any) -> Decimal:
    try:
        numero = Decimal(str(valor))
    except InvalidOperation as exc:
        raise ErroAliquotas(f"Alíquota inválida na tabela: {valor!r}") from exc
    if not numero.is_finite() or numero < 0:
        raise ErroAliquotas(f"Alíquota inválida na tabela: {valor!r}")
    return numero


class TabelaAliquotas:
    def __init__(self, dados: dict[str, Any]):
        # O resumo identifica o conteúdo mesmo se alguém editar a tabela sem trocar a versão.
        resumo = hashlib.sha256(json.dumps(dados, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
        self.versao = f"{dados.get('versao', 'sem-versao')}+{resumo}"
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

    def _seletivo_para(self, ncm: str | None) -> dict[str, Any] | None:
        if not ncm:
            return None
        candidatos = [p for p in self._seletivo if ncm.startswith(p)]
        return self._seletivo[max(candidatos, key=len)] if candidatos else None

    def preencher(self, operacao: dict[str, Any], aceitar_estimativas: bool = False) -> ResultadoPreenchimento:
        """Devolve uma cópia da operação com as alíquotas que faltavam preenchidas.

        Levanta ``ErroAliquotas`` se faltar alíquota para o ano ou se a única
        disponível for estimativa e ``aceitar_estimativas`` for falso.
        """
        resultado = ResultadoPreenchimento(operacao=copy.deepcopy(operacao))
        ano = ano_fato_gerador(operacao)
        if ano < PRIMEIRO_ANO_NOMINAL:
            return resultado

        linha = self._anos.get(ano, {})
        uf = str(operacao.get("uf") or "").upper()
        municipio = str(operacao.get("municipio") or "")
        padrao = {
            "cbs": linha.get("cbs"),
            "ibsEstadual": self._por_uf.get(uf, {}).get(str(ano), linha.get("ibsEstadual")),
            "ibsMunicipal": self._por_municipio.get(municipio, {}).get(str(ano), linha.get("ibsMunicipal")),
        }

        cbs_preenchida = False
        for item in resultado.operacao.get("itens") or []:
            nominais = item.setdefault("aliquotasNominais", {}) or {}
            item["aliquotasNominais"] = nominais
            preencheu = False
            faltantes = [c for c, valor in padrao.items() if nominais.get(c) is None and valor is None]
            if faltantes:
                raise ErroAliquotas(
                    f"Não há alíquota cadastrada para {ano}: {', '.join(faltantes)} (item {item.get('numero')}). "
                    "Informe 'aliquotasNominais' no item."
                )
            regime = regime_com_aliquota_propria(item.get("cClassTrib"))
            if regime and any(nominais.get(c) is None for c in padrao):
                raise ErroAliquotas(
                    f"A alíquota padrão não vale para {regime} (item {item.get('numero')}). "
                    "Informe 'aliquotasNominais' no item."
                )
            for chave, valor in padrao.items():
                if nominais.get(chave) is None:
                    nominais[chave] = _decimal(valor)
                    preencheu = True
                    cbs_preenchida = cbs_preenchida or chave == "cbs"
            if item.get("impostoSeletivo") and not nominais.get("impostoSeletivo"):
                seletivo = self._seletivo_para(item.get("ncm"))
                if seletivo:
                    nominais["impostoSeletivo"] = {k: _decimal(v) for k, v in seletivo.items() if k in ("adValorem", "adRem")}
                    preencheu = True
            if preencheu:
                resultado.itens_preenchidos.append(item.get("numero"))

        if resultado.itens_preenchidos:
            resultado.estimativa = bool(linha.get("estimativa"))
            if resultado.estimativa and not aceitar_estimativas:
                raise ErroAliquotas(
                    f"As alíquotas cadastradas para {ano} são estimativas, não oficiais. "
                    "Informe 'aliquotasNominais' ou aceite estimativas explicitamente (aceitar_estimativas=true)."
                )
            itens = ", ".join(str(n) for n in resultado.itens_preenchidos)
            aviso = f"Alíquotas nominais de {ano} preenchidas pela tabela do gateway nos itens {itens}."
            if resultado.estimativa:
                aviso += " Valores ESTIMADOS, não oficiais."
            if linha.get("fundamento"):
                aviso += f" Fundamento: {linha['fundamento']}."
            resultado.avisos.append(aviso)
            if cbs_preenchida and ano in (2027, 2028):
                resultado.avisos.append(
                    "A CBS preenchida não vale para combustíveis do regime dos arts. 172 a 180 da LC 214/2025; "
                    "nesses casos, informe 'aliquotasNominais'."
                )
        return resultado
