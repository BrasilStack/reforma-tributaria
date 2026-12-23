import json
from decimal import Decimal

import pytest

from brasilstack.reforma_tributaria.aliquotas import ErroAliquotas, TabelaAliquotas

from .conftest import operacao


def tabela(**extra):
    dados = {"anos": {"2027": {"cbs": "8.8", "ibsEstadual": "0.05", "ibsMunicipal": "0.05"},
                      "2033": {"cbs": "8.8", "ibsEstadual": "14.2", "ibsMunicipal": "3.5"}}}
    dados.update(extra)
    return TabelaAliquotas(dados)


def test_2026_nao_recebe_aliquotas_nominais():
    # A calculadora oficial proíbe aliquotasNominais antes de 2027.
    resultado = tabela().preencher(operacao(2026))
    assert "aliquotasNominais" not in resultado.operacao["itens"][0]
    assert resultado.avisos == []


def test_estimativa_exige_opcao_explicita():
    t = TabelaAliquotas({"anos": {"2027": {"cbs": "8.8", "ibsEstadual": "0.05", "ibsMunicipal": "0.05", "estimativa": True}}})
    with pytest.raises(ErroAliquotas, match="estimativas"):
        t.preencher(operacao(2027))
    resultado = t.preencher(operacao(2027), aceitar_estimativas=True)
    assert resultado.estimativa is True
    assert "ESTIMADOS" in resultado.avisos[0]


def test_nao_altera_a_operacao_original():
    original = operacao(2027)
    tabela().preencher(original)
    assert "aliquotasNominais" not in original["itens"][0]


def test_aliquotas_informadas_pelo_cliente_prevalecem():
    op = operacao(2027)
    op["itens"][0]["aliquotasNominais"] = {"cbs": 9.0, "ibsEstadual": 0.05, "ibsMunicipal": 0.05}
    resultado = tabela().preencher(op)
    assert resultado.operacao["itens"][0]["aliquotasNominais"]["cbs"] == 9.0
    assert resultado.itens_preenchidos == []


def test_completa_so_o_campo_que_falta():
    op = operacao(2027)
    op["itens"][0]["aliquotasNominais"] = {"cbs": 9.0}
    nominais = tabela().preencher(op).operacao["itens"][0]["aliquotasNominais"]
    assert nominais == {"cbs": 9.0, "ibsEstadual": Decimal("0.05"), "ibsMunicipal": Decimal("0.05")}


@pytest.mark.parametrize("ano", [2030, 2040])
def test_ano_sem_cadastro_nao_herda_outro_ano(ano):
    with pytest.raises(ErroAliquotas, match=f"cadastrada para {ano}"):
        tabela().preencher(operacao(ano), aceitar_estimativas=True)


@pytest.mark.parametrize("valor", ["abc", "NaN", "-1"])
def test_aliquota_invalida_na_tabela(valor):
    t = TabelaAliquotas({"anos": {"2027": {"cbs": valor, "ibsEstadual": "0", "ibsMunicipal": "0"}}})
    with pytest.raises(ErroAliquotas, match="inválida"):
        t.preencher(operacao(2027))


def test_aliquota_propria_da_uf_e_do_municipio():
    t = tabela(ibsEstadual_por_uf={"RS": {"2033": "12.0"}}, ibsMunicipal_por_municipio={"4314902": {"2033": "4.0"}})
    nominais = t.preencher(operacao(2033)).operacao["itens"][0]["aliquotasNominais"]
    assert nominais["ibsEstadual"] == 12.0 and nominais["ibsMunicipal"] == 4.0


def test_seletivo_pelo_prefixo_mais_longo_do_ncm():
    t = tabela(seletivo_por_ncm={"22": {"adValorem": "5"}, "2203": {"adValorem": "10"}})
    op = operacao(2027)
    op["itens"][0] = {"numero": 1, "ncm": "22030000", "cst": "000", "cClassTrib": "000001", "baseCalculo": 150,
                      "impostoSeletivo": {"cst": "000", "cClassTrib": "000001", "baseCalculo": 150}}
    nominais = t.preencher(op).operacao["itens"][0]["aliquotasNominais"]
    assert nominais["impostoSeletivo"] == {"adValorem": 10.0}


def test_sem_data_do_fato_gerador():
    op = operacao(2027)
    del op["dhFatoGerador"]
    with pytest.raises(ErroAliquotas):
        tabela().preencher(op)


def test_tabela_embutida_2027_usa_valores_oficiais_em_decimal():
    resultado = TabelaAliquotas.carregar().preencher(operacao(2027))
    nominais = resultado.operacao["itens"][0]["aliquotasNominais"]
    assert nominais == {"cbs": Decimal("10.4"), "ibsEstadual": Decimal("0.05"), "ibsMunicipal": Decimal("0.05")}
    assert all(isinstance(v, Decimal) for v in nominais.values())
    assert resultado.estimativa is False
    assert "Resolução do Senado nº 61/2026" in resultado.avisos[0]
    assert "combustíveis" in resultado.avisos[1]


def test_fronteiras_de_ano_na_tabela_embutida():
    t = TabelaAliquotas.carregar()
    antes = t.preencher(operacao(dhFatoGerador="2026-12-31T23:59:59-03:00"))
    assert "aliquotasNominais" not in antes.operacao["itens"][0]
    ultimo = t.preencher(operacao(dhFatoGerador="2027-12-31T23:59:59-03:00"))
    assert ultimo.operacao["itens"][0]["aliquotasNominais"]["cbs"] == Decimal("10.4")
    with pytest.raises(ErroAliquotas, match="2028: cbs "):
        t.preencher(operacao(dhFatoGerador="2028-01-01T00:00:00-03:00"))


def test_2028_completa_ibs_quando_cliente_informa_cbs():
    op = operacao(2028)
    op["itens"][0]["aliquotasNominais"] = {"cbs": Decimal("10")}
    resultado = TabelaAliquotas.carregar().preencher(op)
    assert resultado.operacao["itens"][0]["aliquotasNominais"]["ibsEstadual"] == Decimal("0.05")
    assert not any("combustíveis" in a for a in resultado.avisos)


def test_tabela_embutida_tem_fonte_para_cada_ano_e_nenhuma_estimativa():
    from importlib import resources

    dados = json.loads(resources.files("brasilstack.reforma_tributaria").joinpath("dados/aliquotas.json").read_text("utf-8"))
    ids = {f["id"] for f in dados["fontes"]}
    for linha in dados["anos"].values():
        assert linha["estimativa"] is False
        assert linha["fontes"] and set(linha["fontes"]) <= ids


@pytest.mark.parametrize("classificacao", ["010001", "010002", "221001", "620001"])
def test_regime_com_aliquota_propria_exige_aliquota_informada(classificacao):
    op = operacao(2027)
    op["itens"][0].update(cst=classificacao[:3], cClassTrib=classificacao)
    with pytest.raises(ErroAliquotas, match="padrão não vale"):
        tabela().preencher(op)
    op["itens"][0]["aliquotasNominais"] = {"cbs": "1", "ibsEstadual": "1", "ibsMunicipal": "1"}
    assert tabela().preencher(op).itens_preenchidos == []
