"""Regressão contra a calculadora oficial real, sempre através do gateway.

Os valores esperados foram calculados à mão pela regra publicada (base x alíquota
efetiva de 4 casas, 2 casas por valor, empate para o par), não copiados da saída.

    BRASILSTACK_TESTE_CALCULADORA_URL=http://127.0.0.1:18080/api/calculadora pytest -m regressao
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from brasilstack.reforma_tributaria import ErroMotor, MotorTributario
from brasilstack.reforma_tributaria.api import criar_app
from brasilstack.reforma_tributaria.auth import RegistroChaves
from brasilstack.reforma_tributaria.conferencia import conferir, ler_entrada
from brasilstack.reforma_tributaria.config import Config

URL = os.environ.get("BRASILSTACK_TESTE_CALCULADORA_URL")
# Versões do commit em deploy/calculadora-oficial/VERSAO; mudam junto com ele.
VERSAO_APLICACAO = "1.7.3"
VERSAO_BANCO = "V0074"

pytestmark = [
    pytest.mark.regressao,
    pytest.mark.skipif(not URL, reason="defina BRASILSTACK_TESTE_CALCULADORA_URL"),
]


@pytest.fixture(scope="module")
def motor(tmp_path_factory):
    pasta = tmp_path_factory.mktemp("regressao")
    config = Config(calculadora_url=URL, arquivo_chaves=pasta / "chaves.json", banco_auditoria=pasta / "auditoria.db")
    _, chave = RegistroChaves(config.arquivo_chaves).nova("Empresa Fictícia")
    with TestClient(criar_app(config)) as cliente:
        yield MotorTributario(chave, cliente=cliente)


def op(*itens: dict, data: str = "2027-03-10T10:00:00-03:00", **extra) -> dict:
    return {"dhFatoGerador": data, "municipio": 4314902, "uf": "RS",
            "itens": [{"numero": n, **item} for n, item in enumerate(itens, 1)], **extra}


def integral(base: str) -> dict:
    return {"nbs": "115022000", "cst": "000", "cClassTrib": "000001", "baseCalculo": Decimal(base)}


def educacao(base: str) -> dict:
    return {"nbs": "122011200", "cst": "200", "cClassTrib": "200028", "baseCalculo": Decimal(base)}


def valores(objeto: dict) -> dict[str, Decimal]:
    assert objeto["estadoItem"] in ("CALCULADO", "CALCULO_SIMULADO"), objeto.get("erros")
    g = objeto["tribCalc"]["IBSCBS"]["gIBSCBS"]
    return {"base": Decimal(g["vBC"]), "cbs": Decimal(g["gCBS"]["vCBS"]), "uf": Decimal(g["gIBSUF"]["vIBSUF"]),
            "mun": Decimal(g["gIBSMun"]["vIBSMun"]), "ibs": Decimal(g["vIBS"])}


def esperado(base: str, cbs: str, uf: str, mun: str) -> dict[str, Decimal]:
    return {"base": Decimal(base), "cbs": Decimal(cbs), "uf": Decimal(uf), "mun": Decimal(mun),
            "ibs": Decimal(uf) + Decimal(mun)}


def test_versao_e_a_fixada(motor):
    versoes = motor.calcular(op(integral("100.00")))["versoes"]
    assert versoes["calculadora"] == VERSAO_APLICACAO
    assert versoes["banco_calculadora"] == VERSAO_BANCO


@pytest.mark.parametrize("item, certo", [
    (integral("1000.00"), esperado("1000.00", "104.00", "0.50", "0.50")),
    # 60% de redução: CBS efetiva 4,16% e IBS 0,02% + 0,02%
    (educacao("1200.00"), esperado("1200.00", "49.92", "0.24", "0.24")),
    # cada parcela do IBS (0,006) arredonda antes da soma
    (integral("12.00"), esperado("12.00", "1.25", "0.01", "0.01")),
    # empate exato em 0,025: vai para o par
    (integral("50.00"), esperado("50.00", "5.20", "0.02", "0.02")),
    # cesta básica, redução de 100%
    ({"ncm": "10063021", "cst": "200", "cClassTrib": "200003", "baseCalculo": Decimal("100.00"),
      "quantidade": 20, "unidade": "KG"}, esperado("100.00", "0.00", "0.00", "0.00")),
], ids=["integral", "reducao-60", "arredonda-parcelas", "empate-par", "cesta-basica"])
def test_2027_com_aliquotas_da_tabela(motor, item, certo):
    corpo = motor.calcular(op(item))
    assert corpo["aliquotas_estimadas"] is False
    assert valores(corpo["resultado"]["objetos"][0]) == certo


def test_2026_usa_aliquotas_da_propria_calculadora(motor):
    corpo = motor.calcular(op(integral("1000.00"), data="2026-12-31T23:59:59-03:00"))
    objeto = corpo["resultado"]["objetos"][0]
    assert objeto["estadoItem"] == "CALCULADO"
    assert valores(objeto) == esperado("1000.00", "9.00", "1.00", "0.00")


def test_totais_somam_os_itens_publicados(motor):
    bases = ["0.01", "12.00", "14.00", "50.00", "690.52", "2315.79", "99999.99"]
    resultado = motor.calcular(op(*[integral(b) for b in bases], *[educacao(b) for b in bases]))["resultado"]
    itens = [valores(o) for o in resultado["objetos"]]
    total = resultado["total"]["tribCalc"]["IBSCBSTot"]
    assert len(itens) == 14
    assert Decimal(total["vBCIBSCBS"]) == sum(i["base"] for i in itens) == 2 * sum(map(Decimal, bases))
    assert Decimal(total["gCBS"]["vCBS"]) == sum(i["cbs"] for i in itens)
    assert Decimal(total["gIBS"]["vIBS"]) == sum(i["ibs"] for i in itens)


def test_seletivo_informado_compoe_a_base(motor):
    # Alíquota de IS fictícia, fornecida pelo cliente: 150 + 10% = 165
    item = {"ncm": "22030000", "cst": "000", "cClassTrib": "000001", "quantidade": 12, "unidade": "LT",
            "impostoSeletivo": {"cst": "000", "cClassTrib": "000001", "baseCalculo": Decimal("150.00"), "quantidade": 12,
                                "unidade": "LT", "impostoInformado": Decimal("15.00")},
            "aliquotasNominais": {"impostoSeletivo": {"adValorem": 10}}}
    objeto = motor.calcular(op(item))["resultado"]["objetos"][0]
    assert valores(objeto) == esperado("165.00", "17.16", "0.08", "0.08")
    assert Decimal(objeto["tribCalc"]["IS"]["vIS"]) == Decimal("15.00")


def test_item_inconsistente_nao_derruba_os_demais(motor):
    errado = {"ncm": "02013000", "cst": "200", "cClassTrib": "200035", "baseCalculo": Decimal("80.00")}
    resultado = motor.calcular(op(integral("1000.00"), errado))["resultado"]
    certo, erro = resultado["objetos"]
    assert valores(certo)["cbs"] == Decimal("104.00")
    assert erro["estadoItem"] == "INCONSISTENCIA_ENTRADA"
    assert erro["erros"][0]["code"] == "REG-011"
    assert Decimal(resultado["total"]["tribCalc"]["IBSCBSTot"]["gCBS"]["vCBS"]) == Decimal("104.00")


def test_combustivel_monofasico_nao_e_calculado_com_a_aliquota_padrao(motor):
    # A redução do art. 347 da LC 214/2025 não vale para esses combustíveis.
    item = {"ncm": "27101259", "cst": "620", "cClassTrib": "620001", "baseCalculo": Decimal("1000.00"),
            "quantidade": 100, "unidade": "LT"}
    with pytest.raises(ErroMotor, match="padrão não vale"):
        motor.calcular(op(item))
    item["aliquotasNominais"] = {"cbs": Decimal("10.4"), "ibsEstadual": Decimal("0.05"), "ibsMunicipal": Decimal("0.05")}
    objeto = motor.calcular(op(item))["resultado"]["objetos"][0]
    assert objeto["estadoItem"] == "NAO_IMPLEMENTADO"
    assert not objeto.get("tribCalc")


def test_calculadora_ainda_nao_tem_aliquota_oficial_de_2027(motor):
    # Se falhar, a calculadora passou a trazer 2027: comparar com a tabela do gateway.
    resposta = motor._cliente.get("/v1/dados-abertos/aliquota-uniao", params={"data": "2027-01-01"},
                                  headers=motor._cabecalhos)
    assert resposta.status_code == 404


def test_base_com_frete_desconto_e_tributos(motor):
    # 1.000 + 50 - 100 - 170 - 20 = 760; PIS e Cofins não saem da base em 2027 e saem em 2026.
    dados = {"tipoDocumento": 55, "natureza": "bem", "vProd": Decimal("1000.00"), "vFrete": Decimal("50.00"),
             "vDesc": Decimal("100.00"), "vICMS": Decimal("170.00"), "vFCP": Decimal("20.00"), "vPIS": Decimal("10.00")}
    assert Decimal(motor.base_calculo_nfe({**dados, "anoFatoGerador": 2027})["baseRG"]) == Decimal("760.00")
    assert Decimal(motor.base_calculo_nfe({**dados, "anoFatoGerador": 2026})["baseRG"]) == Decimal("750.00")
    servico = {"anoFatoGerador": 2027, "opSimpNac": "1", "situacao": "comum", "vServ": Decimal("1000.00"),
               "vDescIncond": Decimal("100.00"), "vISSQN": Decimal("45.00")}
    assert Decimal(motor.base_calculo_nfse(servico)["baseRG"]) == Decimal("855.00")


def test_conferencia_em_lote(motor):
    notas = ler_entrada((Path(__file__).parent / "dados/notas-extraidas.jsonl").read_text("utf-8"))
    certo = conferir(notas, motor, uf="RS", municipio=4314902)
    assert certo["resumo"]["situacoes"] == {"conferido": 5, "divergente": 0, "dado_insuficiente": 0, "falha_tecnica": 0}
    assert certo["versoes"][0]["calculadora"] == VERSAO_APLICACAO
    assert "Art. 129" in certo["itens"][1]["fundamento"]["cbs"]

    assert certo["resumo"]["bases"] == {"conferida": 5, "divergente": 0, "nao_verificada": 0}

    campos = [item["campos"] for item in notas[0]["itens"]]
    campos[0]["cbs_aliquota"]["valor"], campos[0]["cbs_valor"]["valor"] = "8.8000", "88.00"
    campos[1]["ncm"]["valor"] = "99999999"
    # Imunidade: a calculadora responde sem grupo de tributo.
    isento = notas[1]["itens"][0]["campos"]
    isento["cst"]["valor"], isento["classificacao"]["valor"] = "410", "410001"
    errado = conferir(notas, motor, uf="RS", municipio=4314902)
    assert [(i["situacao"], i["motivo"]) for i in errado["itens"][:3]] == [
        ("divergente", None), ("dado_insuficiente", "RECUSADO_PELA_CALCULADORA"), ("divergente", None)]
    assert errado["itens"][0]["comparacao"][0]["causas_possiveis"] == ["ALIQUOTA_DIFERENTE"]
    assert errado["itens"][2]["comparacao"][0]["causas_possiveis"] == ["CLASSIFICACAO_SEM_TRIBUTO"]
    assert errado == conferir(notas, motor, uf="RS", municipio=4314902)
