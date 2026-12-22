from brasilstack.reforma_tributaria import ErroMotor, MotorTributario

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
    assert corpo["aliquotas_estimadas"] is True
    assert corpo["resultado"]["objetos"][0]["estadoItem"] == "CALCULO_SIMULADO"
    assert any("cálculo simulado" in a for a in corpo["avisos"])  # aviso repassado da calculadora oficial

    enviado = calculadora_falsa.recebidos[-1]
    assert enviado["itens"][0]["aliquotasNominais"]["cbs"] == 8.8
    assert enviado["id"] and enviado["versao"] == "1.0.0"

    historico = cliente.get(f"/v1/calculos/{corpo['id_calculo']}", headers=cabecalho(ambiente["chave_a"])).json()
    assert historico["operacao"]["itens"][0]["aliquotasNominais"]["cbs"] == 8.8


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
