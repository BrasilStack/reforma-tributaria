import pytest

from brasilstack.reforma_tributaria.aliquotas import ErroAliquotas, TabelaAliquotas

from .conftest import operacao


def tabela(**extra):
    dados = {"anos": {"2027": {"cbs": "8.8", "ibsEstadual": "0.05", "ibsMunicipal": "0.05", "estimativa": True},
                      "2033": {"cbs": "8.8", "ibsEstadual": "14.2", "ibsMunicipal": "3.5"}}}
    dados.update(extra)
    return TabelaAliquotas(dados)


def test_2026_nao_recebe_aliquotas_nominais():
    # A calculadora oficial proíbe aliquotasNominais antes de 2027.
    resultado = tabela().preencher(operacao(2026))
    assert "aliquotasNominais" not in resultado.operacao["itens"][0]
    assert resultado.avisos == []


def test_2027_preenche_e_marca_estimativa():
    resultado = tabela().preencher(operacao(2027))
    assert resultado.operacao["itens"][0]["aliquotasNominais"] == {"cbs": 8.8, "ibsEstadual": 0.05, "ibsMunicipal": 0.05}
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
    assert nominais == {"cbs": 9.0, "ibsEstadual": 0.05, "ibsMunicipal": 0.05}


def test_ano_sem_linha_usa_o_ultimo_ano_anterior():
    nominais = tabela().preencher(operacao(2030)).operacao["itens"][0]["aliquotasNominais"]
    assert nominais["cbs"] == 8.8 and nominais["ibsEstadual"] == 0.05
    nominais = tabela().preencher(operacao(2040)).operacao["itens"][0]["aliquotasNominais"]
    assert nominais["ibsEstadual"] == 14.2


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


def test_tabela_empacotada_carrega():
    assert TabelaAliquotas.carregar().preencher(operacao(2029)).estimativa is True
