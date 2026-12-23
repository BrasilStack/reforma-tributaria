"""Cliente HTTP da calculadora oficial da Receita Federal (regime geral)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from . import decimais


class CalculadoraIndisponivel(RuntimeError):
    """A calculadora oficial não respondeu."""


def _descrever_aviso(cabecalho: str, valor: str) -> str:
    if cabecalho.lower() == "x-warning-dados-simulados":
        return (f"Calculadora oficial: cálculo simulado com alíquotas nominais informadas, "
                f"não oficiais (código {valor}).")
    return f"Calculadora oficial ({cabecalho}): {valor}"


@dataclass
class RespostaCalculadora:
    status: int
    corpo: Any
    avisos: list[str]
    versao_aplicacao: str | None = None
    versao_banco: str | None = None


class CalculadoraOficial:
    def __init__(self, url_base: str, timeout: float = 30.0, transport: httpx.AsyncBaseTransport | None = None):
        self._cliente = httpx.AsyncClient(base_url=url_base.rstrip("/"), timeout=timeout, transport=transport)

    async def fechar(self) -> None:
        await self._cliente.aclose()

    async def _enviar(self, metodo: str, caminho: str, corpo_json: Any = None, **kwargs: Any) -> RespostaCalculadora:
        if corpo_json is not None:
            kwargs["content"] = decimais.escrever(corpo_json).encode()
            kwargs["headers"] = {"Content-Type": "application/json"}
        try:
            resposta = await self._cliente.request(metodo, caminho, **kwargs)
        except httpx.HTTPError as exc:
            raise CalculadoraIndisponivel(f"Falha ao acessar a calculadora oficial: {exc}") from exc
        if resposta.status_code >= 500:
            raise CalculadoraIndisponivel(f"Calculadora oficial respondeu {resposta.status_code}.")
        avisos = [_descrever_aviso(k, v) for k, v in resposta.headers.items() if k.lower().startswith("x-warning")]
        try:
            corpo = decimais.ler(resposta.content)
        except ValueError:
            corpo = resposta.text
        return RespostaCalculadora(
            resposta.status_code,
            corpo,
            avisos,
            versao_aplicacao=resposta.headers.get("x-calc-app-version"),
            versao_banco=resposta.headers.get("x-calc-db-version"),
        )

    async def calcular(self, operacao: dict[str, Any]) -> RespostaCalculadora:
        """Cálculo com observabilidade: erros por item, sem rejeitar a operação inteira."""
        return await self._enviar("POST", "/observabilidade/regime-geral", corpo_json=operacao)

    async def base_calculo(self, dados: dict[str, Any], nfse: bool = False) -> RespostaCalculadora:
        sufixo = "-nfse" if nfse else ""
        return await self._enviar("POST", f"/base-calculo/base-calculo-unificada{sufixo}", corpo_json=dados)

    async def dados_abertos(self, caminho: str, params: dict[str, str]) -> RespostaCalculadora:
        return await self._enviar("GET", f"/dados-abertos/{caminho.lstrip('/')}", params=params)
