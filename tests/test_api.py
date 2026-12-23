import json
import sqlite3
from decimal import Decimal

import pytest

from brasilstack.reforma_tributaria import ErroMotor, MotorTributario
from brasilstack.reforma_tributaria.aliquotas import TabelaAliquotas
from brasilstack.reforma_tributaria.auditoria import Auditoria

from .conftest import operacao


def cabecalho(chave):
    return {"X-API-Key": chave}


def test_sem_chave_retorna_401(ambiente):
    resposta = ambiente["cliente"].post("/v1/calculos", json=operacao())
    assert resposta.status_code == 401


def test_chave_invalida_retorna_401(ambiente):
    resposta = ambiente["cliente"].post("/v1/calculos", json=operacao(), headers=cabecalho("mt_falsa"))
    assert resposta.status_code == 401


def test_chave_revogada_retorna_401(ambiente):
    registro = ambiente["registro"]
    identificador = next(c["id"] for c in registro.listar() if c["empresa"] == "Empresa B")
    assert registro.revogar(identificador)
    resposta = ambiente["cliente"].post("/v1/calculos", json=operacao(), headers=cabecalho(ambiente["chave_b"]))
    assert resposta.status_code == 401


def test_calculo_2027_preenche_aliquotas_e_audita(ambiente, calculadora_falsa):
    cliente = ambiente["cliente"]
    resposta = cliente.post("/v1/calculos", json=operacao(2027), headers=cabecalho(ambiente["chave_a"]))
    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["aliquotas_estimadas"] is False
    assert corpo["resultado"]["objetos"][0]["estadoItem"] == "CALCULO_SIMULADO"
    assert any("cálculo simulado" in a for a in corpo["avisos"])  # aviso repassado da calculadora oficial

    enviado = calculadora_falsa.recebidos[-1]
    assert enviado["itens"][0]["aliquotasNominais"]["cbs"] == 10.4
    assert enviado["id"] and enviado["versao"] == "1.0.0"

    historico = cliente.get(f"/v1/calculos/{corpo['id_calculo']}", headers=cabecalho(ambiente["chave_a"])).json()
    assert historico["operacao"]["itens"][0]["aliquotasNominais"]["cbs"] == 10.4


def test_bearer_tambem_autentica(ambiente):
    resposta = ambiente["cliente"].post("/v1/calculos", json=operacao(2026),
                                         headers={"Authorization": f"Bearer {ambiente['chave_a']}"})
    assert resposta.status_code == 200
    assert resposta.json()["aliquotas_estimadas"] is False


def test_historico_isolado_por_empresa(ambiente):
    cliente = ambiente["cliente"]
    id_a = cliente.post("/v1/calculos", json=operacao(), headers=cabecalho(ambiente["chave_a"])).json()["id_calculo"]
    assert cliente.get(f"/v1/calculos/{id_a}", headers=cabecalho(ambiente["chave_b"])).status_code == 404
    assert cliente.get("/v1/calculos", headers=cabecalho(ambiente["chave_b"])).json() == []
    assert len(cliente.get("/v1/calculos", headers=cabecalho(ambiente["chave_a"])).json()) == 1


def test_operacao_sem_itens_retorna_422(ambiente):
    resposta = ambiente["cliente"].post("/v1/calculos", json=operacao(itens=[]), headers=cabecalho(ambiente["chave_a"]))
    assert resposta.status_code == 422


def test_calculadora_fora_do_ar_retorna_503(ambiente, calculadora_falsa):
    calculadora_falsa.fora_do_ar = True
    resposta = ambiente["cliente"].post("/v1/calculos", json=operacao(), headers=cabecalho(ambiente["chave_a"]))
    assert resposta.status_code == 503
    assert ambiente["cliente"].get("/saude").status_code == 503


def test_dados_abertos_rejeita_caminho_suspeito(ambiente):
    resposta = ambiente["cliente"].get("/v1/dados-abertos/..%2F..%2Factuator", headers=cabecalho(ambiente["chave_a"]))
    assert resposta.status_code in (400, 404)


def test_sdk(ambiente):
    motor = MotorTributario(ambiente["chave_a"], cliente=ambiente["cliente"])
    resultado = motor.calcular(operacao(2027))
    assert motor.calculo(resultado["id_calculo"])["status_http"] == 200
    assert motor.calculos()[0]["id"] == resultado["id_calculo"]

    sem_chave = MotorTributario("mt_errada", cliente=ambiente["cliente"])
    try:
        sem_chave.calcular(operacao())
    except ErroMotor as erro:
        assert erro.status == 401
    else:
        raise AssertionError("esperava ErroMotor")


def test_ano_sem_aliquota_oficial_retorna_422_sem_calcular(ambiente, calculadora_falsa):
    resposta = ambiente["cliente"].post("/v1/calculos", json=operacao(2028), headers=cabecalho(ambiente["chave_a"]))
    assert resposta.status_code == 422
    assert "2028" in resposta.json()["detail"]
    assert calculadora_falsa.recebidos == []


def test_estimativa_da_tabela_propria_so_com_parametro(ambiente):
    cliente, chave = ambiente["cliente"], cabecalho(ambiente["chave_a"])
    cliente.app.state.tabela = TabelaAliquotas(
        {"anos": {"2029": {"cbs": "1", "ibsEstadual": "1", "ibsMunicipal": "1", "estimativa": True}}})
    assert cliente.post("/v1/calculos", json=operacao(2029), headers=chave).status_code == 422
    resposta = cliente.post("/v1/calculos?aceitar_estimativas=true", json=operacao(2029), headers=chave)
    assert resposta.status_code == 200
    assert resposta.json()["aliquotas_estimadas"] is True
    motor = MotorTributario(ambiente["chave_a"], cliente=cliente)
    assert motor.calcular(operacao(2029), aceitar_estimativas=True)["aliquotas_estimadas"] is True


def test_decimais_exatos_ate_a_calculadora_e_no_historico(ambiente, calculadora_falsa):
    exato = "12345678901234567.89"  # não cabe em float
    corpo = json.dumps(operacao(2027)).replace("1200.0", exato)
    cliente, chave = ambiente["cliente"], cabecalho(ambiente["chave_a"])
    resposta = cliente.post("/v1/calculos", content=corpo, headers={**chave, "Content-Type": "application/json"})
    assert resposta.status_code == 200
    assert exato in calculadora_falsa.textos[-1]
    assert '"cbs": 10.4' in calculadora_falsa.textos[-1]
    historico = cliente.get(f"/v1/calculos/{resposta.json()['id_calculo']}", headers=chave)
    assert exato in historico.text

    op = operacao(2027)
    op["itens"][0]["baseCalculo"] = Decimal(exato)
    motor = MotorTributario(ambiente["chave_a"], cliente=cliente)
    id_calculo = motor.calcular(op)["id_calculo"]
    assert motor.calculo(id_calculo)["operacao"]["itens"][0]["baseCalculo"] == Decimal(exato)


@pytest.mark.parametrize("corpo", ["{", "[]", '{"itens": [NaN]}', ""])
def test_corpo_invalido_retorna_422(ambiente, corpo):
    resposta = ambiente["cliente"].post("/v1/calculos", content=corpo, headers=cabecalho(ambiente["chave_a"]))
    assert resposta.status_code == 422


def test_versoes_no_resultado_e_no_historico(ambiente):
    cliente, chave = ambiente["cliente"], cabecalho(ambiente["chave_a"])
    corpo = cliente.post("/v1/calculos", json=operacao(2027), headers=chave).json()
    versoes = corpo["versoes"]
    assert versoes["calculadora"] == "teste" and versoes["banco_calculadora"] == "V0000"
    assert versoes["tabela_aliquotas"] == TabelaAliquotas.carregar().versao
    assert cliente.get(f"/v1/calculos/{corpo['id_calculo']}", headers=chave).json()["versoes"] == versoes


def test_versao_da_tabela_muda_com_o_conteudo():
    linha = {"cbs": "1", "ibsEstadual": "1", "ibsMunicipal": "1"}
    a = TabelaAliquotas({"versao": "x", "anos": {"2027": linha}})
    b = TabelaAliquotas({"versao": "x", "anos": {"2027": {**linha, "cbs": "2"}}})
    assert a.versao.startswith("x+") and a.versao != b.versao


def test_historico_antigo_sem_versoes_continua_legivel(tmp_path):
    caminho = tmp_path / "antigo.db"
    with sqlite3.connect(caminho) as banco:
        banco.execute("CREATE TABLE calculos (id TEXT PRIMARY KEY, empresa TEXT NOT NULL, criado_em TEXT NOT NULL, "
                      "status_http INTEGER NOT NULL, quantidade_itens INTEGER NOT NULL, operacao TEXT NOT NULL, "
                      "resposta TEXT NOT NULL, avisos TEXT NOT NULL)")
        banco.execute("INSERT INTO calculos VALUES ('1', 'A', '2026-01-01', 200, 1, '{}', '{}', '[]')")
    auditoria = Auditoria(caminho)
    assert auditoria.obter("A", "1")["versoes"] == {}
    novo = auditoria.registrar("A", {}, {}, 200, [], {"calculadora": "1"})
    assert auditoria.obter("A", novo)["versoes"] == {"calculadora": "1"}
    auditoria.fechar()
