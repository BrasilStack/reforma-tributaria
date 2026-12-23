"""SDK Python para a API do BrasilStack Reforma Tributária.

    from brasilstack.reforma_tributaria import MotorTributario

    with MotorTributario(chave_api="mt_...", url="https://api.exemplo.com.br") as motor:
        resultado = motor.calcular({
            "dhFatoGerador": "2027-03-10T10:00:00-03:00",
            "uf": "RS", "municipio": 4314902,
            "itens": [{"numero": 1, "nbs": "122011200", "cst": "200",
                       "cClassTrib": "200028", "baseCalculo": 1200.00}],
        })
"""

from __future__ import annotations

from typing import Any

import httpx

from . import decimais


class ErroMotor(RuntimeError):
    def __init__(self, status: int, detalhe: Any):
        super().__init__(f"HTTP {status}: {detalhe}")
        self.status = status
        self.detalhe = detalhe


class MotorTributario:
    def __init__(
        self,
        chave_api: str,
        url: str = "http://localhost:8000",
        timeout: float = 30.0,
        cliente: httpx.Client | None = None,
    ):
        self._cliente = cliente or httpx.Client(base_url=url.rstrip("/"), timeout=timeout)
        self._cabecalhos = {"X-API-Key": chave_api}

    def __enter__(self) -> "MotorTributario":
        return self

    def __exit__(self, *_: object) -> None:
        self.fechar()

    def fechar(self) -> None:
        self._cliente.close()

    def _pedir(self, metodo: str, caminho: str, json: Any = None, **kwargs: Any) -> Any:
        cabecalhos = dict(self._cabecalhos)
        if json is not None:
            kwargs["content"] = decimais.escrever(json).encode()
            cabecalhos["Content-Type"] = "application/json"
        resposta = self._cliente.request(metodo, caminho, headers=cabecalhos, **kwargs)
        try:
            corpo = decimais.ler(resposta.content)
        except ValueError:
            corpo = resposta.text
        if resposta.status_code >= 400:
            raise ErroMotor(resposta.status_code, corpo.get("detail", corpo) if isinstance(corpo, dict) else corpo)
        return corpo

    def calcular(self, operacao: dict[str, Any], aceitar_estimativas: bool = False) -> dict[str, Any]:
        """Calcula CBS/IBS/IS. Erros de item vêm em ``resultado.objetos[].erros``, não como exceção.

        Números não inteiros voltam como ``Decimal``.
        """
        params = {"aceitar_estimativas": "true"} if aceitar_estimativas else None
        return self._pedir("POST", "/v1/calculos", json=operacao, params=params)

    def calculos(self, limite: int = 50) -> list[dict[str, Any]]:
        return self._pedir("GET", "/v1/calculos", params={"limite": limite})

    def calculo(self, id_calculo: str) -> dict[str, Any]:
        return self._pedir("GET", f"/v1/calculos/{id_calculo}")

    def base_calculo_nfe(self, dados: dict[str, Any]) -> dict[str, Any]:
        return self._pedir("POST", "/v1/base-calculo/nfe", json=dados)

    def base_calculo_nfse(self, dados: dict[str, Any]) -> dict[str, Any]:
        return self._pedir("POST", "/v1/base-calculo/nfse", json=dados)

    def dados_abertos(self, caminho: str, **params: Any) -> Any:
        """Ex.: ``motor.dados_abertos("ncm", ncm="22030000", data="2027-01-01")``."""
        return self._pedir("GET", f"/v1/dados-abertos/{caminho.lstrip('/')}", params=params)
