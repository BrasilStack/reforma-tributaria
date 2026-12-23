from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from brasilstack.reforma_tributaria.aliquotas import TabelaAliquotas
from brasilstack.reforma_tributaria.api import criar_app
from brasilstack.reforma_tributaria.auditoria import Auditoria
from brasilstack.reforma_tributaria.auth import RegistroChaves
from brasilstack.reforma_tributaria.calculadora import CalculadoraOficial
from brasilstack.reforma_tributaria.config import Config


class CalculadoraFalsa:
    """Imita a calculadora oficial e guarda o que recebeu."""

    def __init__(self):
        self.recebidos: list[dict] = []
        self.textos: list[str] = []
        self.fora_do_ar = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fora_do_ar:
            raise httpx.ConnectError("recusada", request=request)
        if request.url.path.endswith("/dados-abertos/versao"):
            return httpx.Response(200, json={"versaoApp": "teste", "versaoDb": "V0000"})
        corpo = json.loads(request.content or b"{}")
        self.recebidos.append(corpo)
        self.textos.append(request.content.decode())
        objetos = [{"nObj": i["numero"], "estadoItem": "CALCULO_SIMULADO"} for i in corpo.get("itens", [])]
        return httpx.Response(200, json={"objetos": objetos, "total": {}},
                              headers={"x-warning-dados-simulados": "6", "X-CALC-APP-VERSION": "teste",
                                       "X-CALC-DB-VERSION": "V0000"})


@pytest.fixture
def calculadora_falsa():
    return CalculadoraFalsa()


@pytest.fixture
def ambiente(tmp_path: Path, calculadora_falsa):
    config = Config(arquivo_chaves=tmp_path / "chaves.json", banco_auditoria=tmp_path / "auditoria.db")
    registro = RegistroChaves(config.arquivo_chaves)
    _, chave_a = registro.nova("Empresa A")
    _, chave_b = registro.nova("Empresa B")
    calculadora = CalculadoraOficial("http://calc/api/calculadora", transport=httpx.MockTransport(calculadora_falsa))
    app = criar_app(config, calculadora=calculadora, tabela=TabelaAliquotas.carregar(),
                    auditoria=Auditoria(config.banco_auditoria))
    with TestClient(app) as cliente:
        yield {"cliente": cliente, "chave_a": chave_a, "chave_b": chave_b, "registro": registro}


def operacao(ano: int = 2027, **extra) -> dict:
    base = {
        "dhFatoGerador": f"{ano}-03-10T10:00:00-03:00",
        "municipio": 4314902,
        "uf": "RS",
        "itens": [{"numero": 1, "nbs": "122011200", "cst": "200", "cClassTrib": "200028", "baseCalculo": 1200.00}],
    }
    base.update(extra)
    return base
