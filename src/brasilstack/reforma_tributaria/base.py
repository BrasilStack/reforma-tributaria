"""Conferência da base de cálculo do IBS e da CBS informada na nota.

A base esperada vem do serviço da calculadora oficial, a partir dos valores escritos na
nota. Só é comparada quando esses valores bastam: caso que a fórmula oficial não trata, ou
que depende de interpretação, sai como ``nao_verificada`` com o motivo.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .sdk import ErroMotor, MotorTributario

# campo extraído: (campo da calculadora, compõe a base?)
_NFE = {
    "valor_bruto": ("vProd", True), "valor_frete": ("vFrete", True), "valor_seguro": ("vSeg", True),
    "valor_outros": ("vOutro", True), "valor_desconto": ("vDesc", False), "icms_valor": ("vICMS", False),
    "icms_fcp": ("vFCP", False), "icms_monofasico": ("vICMSMono", False), "icms_uf_destino": ("vICMSUFDest", False),
    "icms_uf_destino_fcp": ("vFCPUFDest", False), "issqn_valor": ("vISSQN", False), "pis_valor": ("vPIS", False),
    "cofins_valor": ("vCOFINS", False),
}
_NFSE = {
    "valor_bruto": ("vServ", True), "valor_desconto": ("vDescIncond", False), "issqn_valor": ("vISSQN", False),
    "pis_valor": ("vPIS", False), "cofins_valor": ("vCOFINS", False),
}
_FALHAS_SEGUIDAS = 3
_SO_ATE_2026 = ("pis_valor", "cofins_valor")
_ICMS_RETIDO = ("icms_st", "icms_st_fcp", "icms_st_retido", "icms_efetivo", "icms_monofasico_retencao", "icms_monofasico_retido")
_CST_ICMS_RETIDO = ("10", "15", "30", "60", "61", "70")
DECIMAIS = {*_NFE, *_NFSE, *_ICMS_RETIDO, "icms_desonerado", "importacao_valor"}


class ServicoBase:
    """Consulta a base oficial, sem repetir pedidos iguais no mesmo lote."""

    def __init__(self, motor: MotorTributario):
        self._motor = motor
        self._feitos: dict[tuple, dict[str, Any]] = {}
        self._falhas = 0

    def conferir(self, item: dict[str, Any], tipo: str, ano: int, tolerancia: Decimal) -> dict[str, Any]:
        """Erro de rede ou do servidor sobe para quem chama; recusa do cálculo vira ``nao_verificada``."""
        campos = {nome: campo["valor"] for nome, campo in item["campos"].items()}
        motivo = _impedimento(item, campos, tipo)
        if motivo:
            return _nao_verificada(motivo)
        mapa = _NFSE if tipo == "nfse" else _NFE
        usados = {nome: Decimal(campos[nome]) for nome in mapa if nome in campos}
        dados: dict[str, Any] = {"anoFatoGerador": ano, **{mapa[nome][0]: valor for nome, valor in usados.items()}}
        if tipo == "nfse":
            dados.update(opSimpNac="1", situacao="comum")
        else:
            dados.update(tipoDocumento=65 if tipo == "nfce" else 55, natureza="servico" if "issqn_valor" in campos else "bem")
        try:
            resposta = self._pedir(tipo, dados)
        except ErroMotor as exc:
            if exc.status in (400, 422):
                return _nao_verificada("recusada pela calculadora")
            raise
        if resposta.get("erros"):
            return _nao_verificada("recusada pela calculadora")
        esperada, informada = Decimal(resposta["baseRG"]), Decimal(campos["base"])
        divergente = abs(informada - esperada) > tolerancia
        if ano > 2026:
            usados = {nome: valor for nome, valor in usados.items() if nome not in _SO_ATE_2026}
        return {"situacao": "divergente" if divergente else "conferida", "esperada": esperada, "motivo": None,
                "causas": _causas(informada, esperada, usados, mapa) if divergente else []}

    def _pedir(self, tipo: str, dados: dict[str, Any]) -> dict[str, Any]:
        chave = (tipo, *sorted((k, str(v)) for k, v in dados.items()))
        if chave not in self._feitos:
            # Com o serviço fora do ar, não espera o tempo limite de cada item restante.
            if self._falhas >= _FALHAS_SEGUIDAS:
                raise ErroMotor(503, "não tentado após falhas seguidas")
            self._falhas += 1
            calcular = self._motor.base_calculo_nfse if tipo == "nfse" else self._motor.base_calculo_nfe
            try:
                self._feitos[chave] = calcular(dados)
            except ErroMotor as exc:
                if exc.status < 500:
                    self._falhas = 0
                raise
            self._falhas = 0
        return self._feitos[chave]


def _nao_verificada(motivo: str) -> dict[str, Any]:
    return {"situacao": "nao_verificada", "esperada": None, "motivo": motivo, "causas": []}


def _impedimento(item, campos, tipo) -> str | None:
    if "issqn_valor" not in campos and "issqn_valor" not in item["ausentes"]:
        return "extração anterior ao contrato 1.2 do fiscal"
    if "valor_bruto" not in campos:
        return "valor do item ausente"
    if tipo == "nfse":
        # 99.03: locação e cessão de imóveis, com redutores próprios.
        return "operação com imóvel" if campos.get("servico_nacional", "").startswith("9903") else None
    if campos.get("compoe_total") != "1":
        return "item não compõe o total da nota"
    if "bem_usado" in campos:
        return "bem móvel usado"
    if campos.get("cfop", "").startswith("3") or _valor(campos, "importacao_valor"):
        return "importação"
    if campos.get("icms_cst") in _CST_ICMS_RETIDO or any(_valor(campos, nome) for nome in _ICMS_RETIDO):
        return "ICMS por substituição tributária ou retido antes"
    if _valor(campos, "icms_desonerado"):
        return "ICMS desonerado"
    return None


def _valor(campos, nome) -> Decimal:
    return Decimal(campos.get(nome, "0"))


def _causas(informada, esperada, usados, mapa) -> list[str]:
    """Só aponta o componente cuja troca, sozinha, reproduz a base informada."""
    causas = []
    for nome, valor in usados.items():
        soma = mapa[nome][1]
        if valor and nome != "valor_bruto" and informada == esperada + (-valor if soma else valor):
            causas.append(f"{nome.upper()}_{'NAO_SOMADO' if soma else 'NAO_EXCLUIDO'}")
    if not causas and informada == usados["valor_bruto"]:
        causas.append("BASE_IGUAL_AO_VALOR_BRUTO")
    return causas or ["NAO_IDENTIFICADA"]
