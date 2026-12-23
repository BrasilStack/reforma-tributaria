import copy
import csv
import io
import json
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

import httpx
import pytest

from brasilstack.reforma_tributaria import ErroMotor
from brasilstack.reforma_tributaria import conferencia_cli
from brasilstack.reforma_tributaria.conferencia import (ConfiguracaoInvalida, EntradaInvalida, conferir, ler_entrada,
                                                        para_csv)

TEXTO = (Path(__file__).parent / "dados/notas-extraidas.jsonl").read_text("utf-8")
D = Decimal


class MotorFalso:
    """Responde no formato da calculadora oficial, com as alíquotas de 2027."""

    def __init__(self, erro=None, alterar=None, erro_base=None):
        self.erro, self.alterar, self.pedidos = erro, alterar, []
        self.erro_base, self.bases = erro_base, []

    def calcular(self, operacao):
        self.pedidos.append(operacao)
        if self.erro:
            raise self.erro
        resposta = {"versoes": {"gateway": "t", "calculadora": "t"}, "avisos": ["Aviso."],
                    "resultado": {"objetos": [self._objeto(i) for i in operacao["itens"]]}}
        if self.alterar:
            self.alterar(resposta["resultado"]["objetos"])
        return resposta

    def base_calculo_nfe(self, dados):
        self.bases.append(dados)
        if self.erro_base:
            raise self.erro_base
        soma = sum(dados.get(c, D(0)) for c in ("vProd", "vFrete", "vSeg", "vOutro"))
        fora = ("vDesc", "vICMS", "vFCP", "vICMSMono", "vICMSUFDest", "vFCPUFDest", "vISSQN")
        return {"baseRG": str(soma - sum(dados.get(c, D(0)) for c in fora)), "avisos": []}

    def base_calculo_nfse(self, dados):
        self.bases.append(dados)
        return {"baseRG": str(dados["vServ"] - dados.get("vDescIncond", D(0)) - dados.get("vISSQN", D(0))), "erros": []}

    @staticmethod
    def _objeto(item):
        tributo = {"memoriaCalculo": {"cbs": "Art. fictício", "ibsUF": "u", "ibsMun": "m"}}
        if not item["cst"].startswith("4"):
            reducao = D("60.00") if item["cst"] == "200" else None

            def grupo(sufixo, aliquota):
                efetiva = (aliquota * (100 - (reducao or 0)) / 100).quantize(D("0.0001"), ROUND_HALF_EVEN)
                valor = (item["baseCalculo"] * efetiva / 100).quantize(D("0.01"), ROUND_HALF_EVEN)
                red = {"gRed": {"pRedAliq": str(reducao), "pAliqEfet": f"{efetiva:.2f}"}} if reducao else {}
                return {f"p{sufixo}": f"{aliquota:.2f}", **red, f"v{sufixo}": str(valor)}

            uf, mun = grupo("IBSUF", D("0.05")), grupo("IBSMun", D("0.05"))
            tributo["gIBSCBS"] = {"vBC": str(item["baseCalculo"]), "gIBSUF": uf, "gIBSMun": mun,
                                  "vIBS": str(D(uf["vIBSUF"]) + D(mun["vIBSMun"])), "gCBS": grupo("CBS", D("10.4"))}
        return {"nObj": item["numero"], "estadoItem": "CALCULO_SIMULADO", "tribCalc": {"IBSCBS": tributo}}


def nota(indice=0):
    return copy.deepcopy(ler_entrada(TEXTO)[indice])


def mudar(alvo, posicao=1, **valores):
    """Troca campos do item; ``None`` move o campo para ausentes."""
    item = alvo["itens"][posicao - 1]
    for nome, valor in valores.items():
        if valor is None:
            item["campos"].pop(nome, None)
            item["ausentes"].append(nome)
        else:
            item["campos"][nome] = {"valor": valor, "caminho": f"/x/{nome}", "linha": 1}
    return alvo


def rodar(*notas, motor=None, **extra):
    relatorio = conferir(notas, motor or MotorFalso(), **{"uf": "RS", "municipio": 4314902, **extra})
    resumo = relatorio["resumo"]
    assert sum(resumo["situacoes"].values()) == resumo["linhas"] == len(relatorio["itens"])
    assert resumo["linhas"] == sum(max(1, len(n["itens"])) for n in notas)
    return relatorio


def campo(linha, nome):
    return next(c for c in linha["comparacao"] if c["campo"] == nome)


def test_notas_ficticias_conferem():
    relatorio = rodar(*ler_entrada(TEXTO))
    assert relatorio["resumo"]["situacoes"]["conferido"] == 5
    assert relatorio["versoes"] == [{"gateway": "t", "calculadora": "t"}]
    assert relatorio["itens"][0]["fundamento"]["cbs"] == "Art. fictício"


def test_valor_divergente_mostra_diferenca_e_local():
    relatorio = rodar(mudar(nota(), cbs_valor="100.00"))
    linha, outra = relatorio["itens"]
    achado = campo(linha, "cbs_valor")
    assert (linha["situacao"], outra["situacao"]) == ("divergente", "conferido")
    assert (achado["informado"], achado["recalculado"], achado["diferenca"]) == ("100.00", "104.00", "-4.00")
    assert achado["causas_possiveis"] == ["NAO_IDENTIFICADA"]
    assert achado["caminho"] == "/x/cbs_valor"
    assert relatorio["resumo"]["diferencas"]["cbs_valor"] == {"informado_a_mais": "0.00", "informado_a_menos": "4.00"}


@pytest.mark.parametrize("posicao, valores, causa", [
    (1, {"cbs_aliquota": "8.8000", "cbs_valor": "88.00"}, "ALIQUOTA_DIFERENTE"),
    (2, {"cbs_valor": "124.80", "cbs_reducao": None, "cbs_aliquota_efetiva": None}, "REDUCAO_NAO_APLICADA"),
    (2, {"cbs_valor": "87.36", "cbs_reducao": "30.0000", "cbs_aliquota_efetiva": "7.2800"}, "REDUCAO_DIFERENTE"),
])
def test_causa_so_quando_reproduz_o_valor(posicao, valores, causa):
    linha = rodar(mudar(nota(), posicao, **valores))["itens"][posicao - 1]
    assert campo(linha, "cbs_valor")["causas_possiveis"] == [causa]


def test_arredondamento_e_tolerancia():
    # 12,00 x 10,4% = 1,248 e 12,00 x 0,05% = 0,006
    alvo = mudar(nota(), base="12.00", cbs_valor="1.24", ibs_uf_valor="0.01", ibs_municipio_valor="0.01", ibs_valor="0.02",
                 valor_bruto="12.00")
    linha = rodar(alvo)["itens"][0]
    assert campo(linha, "cbs_valor")["causas_possiveis"] == ["ARREDONDAMENTO"]
    assert rodar(alvo, tolerancia=D("0.01"))["itens"][0]["situacao"] == "conferido"


def test_total_do_ibs():
    linha = rodar(mudar(nota(), ibs_valor="1.01"))["itens"][0]
    assert campo(linha, "ibs_valor")["causas_possiveis"] == ["TOTAL_DO_IBS_DIFERE_DA_SOMA"]
    linha = rodar(mudar(nota(), ibs_uf_valor="0.60", ibs_valor="1.10"))["itens"][0]
    assert campo(linha, "ibs_valor")["causas_possiveis"] == ["REFLEXO_DAS_PARCELAS_DO_IBS"]


def test_aliquota_errada_diverge_mesmo_com_valor_certo():
    linha = rodar(mudar(nota(), cbs_aliquota="10.5000"), tolerancia=D("5"))["itens"][0]
    assert linha["situacao"] == "divergente"
    assert [c["campo"] for c in linha["comparacao"] if c["divergente"]] == ["cbs_aliquota"]


def test_percentual_com_duas_casas_e_comparado_na_precisao_informada():
    def reducao_30(objetos):
        for esfera, sufixo in (("gIBSUF", "IBSUF"), ("gIBSMun", "IBSMun")):
            objetos[0]["tribCalc"]["IBSCBS"]["gIBSCBS"][esfera]["gRed"]["pRedAliq"] = "30.00"

    # 0,05% com redução de 30% = 0,035%, que a NFS-e só consegue escrever com 2 casas.
    for texto, diverge in (("0.03", False), ("0.04", False), ("0.02", True), ("0.05", True)):
        alvo = mudar(nota(2), ibs_uf_reducao="30.00", ibs_uf_aliquota_efetiva=texto)
        linha = rodar(alvo, motor=MotorFalso(alterar=reducao_30))["itens"][0]
        assert campo(linha, "ibs_uf_aliquota_efetiva")["divergente"] is diverge


VAZIO = dict.fromkeys(["base", "cbs_valor", "ibs_uf_valor", "ibs_municipio_valor", "ibs_valor"])


def test_classificacao_sem_tributo():
    isento = {"cst": "410", "classificacao": "410001"}
    linha = rodar(mudar(nota(), **isento, **VAZIO))["itens"][0]
    assert (linha["situacao"], linha["motivo"]) == ("conferido", "SEM_TRIBUTO_NA_NOTA_E_NO_CALCULO")
    linha = rodar(mudar(nota(), **isento))["itens"][0]
    assert linha["situacao"] == "divergente"
    assert campo(linha, "cbs_valor")["causas_possiveis"] == ["CLASSIFICACAO_SEM_TRIBUTO"]
    linha = rodar(mudar(nota(), **VAZIO))["itens"][0]
    assert (linha["situacao"], linha["motivo"]) == ("dado_insuficiente", "CAMPO_AUSENTE")


def documento(alvo, **valores):
    for nome, valor in valores.items():
        if valor is None:
            alvo["documento"]["campos"].pop(nome)
        else:
            alvo["documento"]["campos"][nome] = {"valor": valor, "caminho": "/x", "linha": 1}
    return alvo


@pytest.mark.parametrize("alvo, motivo", [
    (documento(nota(), regime_emitente="1"), "CASO_NAO_COBERTO"),
    (documento(nota(2), situacao_simples="3"), "CASO_NAO_COBERTO"),
    (documento(nota(), finalidade="4"), "CASO_NAO_COBERTO"),
    (documento(nota(), compra_publica_ente="1"), "CASO_NAO_COBERTO"),
    (documento(nota(), data_emissao=None), "CAMPO_AUSENTE"),
    (documento(nota(), regime_emitente=None), "CAMPO_AUSENTE"),
    (documento(nota(2), competencia="2026-12-31"), "DATA_AMBIGUA"),
    (mudar(nota(), cbs_diferimento_valor="1.00"), "CASO_NAO_COBERTO"),
    (mudar(nota(), cbs_valor=None), "CAMPO_AUSENTE"),
    (mudar(nota(), cst=None), "CAMPO_AUSENTE"),
    (mudar(nota(), cbs_aliquota=None), "CAMPO_AUSENTE"),
])
def test_caso_nao_coberto_nao_vira_divergencia_nem_acerto(alvo, motivo):
    motor = MotorFalso()
    linha = rodar(alvo, motor=motor)["itens"][0]
    assert (linha["situacao"], linha["motivo"]) == ("dado_insuficiente", motivo)
    assert all(i["numero"] != 1 for p in motor.pedidos for i in p["itens"])


def test_grupo_nao_mapeado_e_campo_ilegivel():
    alvo = nota()
    alvo["itens"][0]["nao_mapeados"] = ["/NFe/infNFe/det[1]/imposto/IBSCBS/gIBSCBSMono"]
    alvo["itens"][1]["campos"].pop("cbs_valor")
    alvo["itens"][1]["ilegiveis"] = {"cbs_valor": {"motivo": "REPETIDO", "caminho": "/x", "linha": 1}}
    assert [(i["motivo"], i["detalhe"]) for i in rodar(alvo)["itens"]] == [
        ("GRUPO_NAO_COBERTO", "gIBSCBSMono"), ("CAMPO_ILEGIVEL", "cbs_valor")]


def test_nota_ilegivel_ocupa_uma_linha():
    ruim = {"contrato": "1.0", "sha256": "a" * 64, "moeda": "BRL", "documento": None, "itens": [], "problemas": [],
            "validacao": {"situacao": "recusado", "tipo": None, "problemas": [{"codigo": "XML_MALFORMADO"}]}}
    linha, *_ = rodar(ruim, nota())["itens"]
    assert (linha["situacao"], linha["motivo"], linha["detalhe"]) == ("dado_insuficiente", "DOCUMENTO_NAO_LIDO", "XML_MALFORMADO")


def test_respostas_da_calculadora():
    def alterar(objetos):
        objetos[0] = {"nObj": 1, "estadoItem": "INCONSISTENCIA_ENTRADA", "erros": [{"code": "REG-002", "detail": "NCM"}]}
        objetos.pop(1)

    primeira, segunda = rodar(nota(), motor=MotorFalso(alterar=alterar))["itens"]
    assert (primeira["situacao"], primeira["motivo"], primeira["detalhe"]) == (
        "dado_insuficiente", "RECUSADO_PELA_CALCULADORA", "REG-002: NCM")
    assert (segunda["situacao"], segunda["motivo"]) == ("falha_tecnica", "ITEM_SEM_RESPOSTA")

    def base_trocada(objetos):
        objetos[0]["tribCalc"]["IBSCBS"]["gIBSCBS"]["vBC"] = "1.00"

    assert rodar(nota(), motor=MotorFalso(alterar=base_trocada))["itens"][0]["motivo"] == "RESPOSTA_INESPERADA"


def test_ano_sem_aliquota_e_insuficiente():
    linha = rodar(nota(), motor=MotorFalso(ErroMotor(422, "Não há alíquota")))["itens"][0]
    assert (linha["situacao"], linha["motivo"]) == ("dado_insuficiente", "CALCULO_RECUSADO")


def test_gateway_fora_do_ar_para_de_tentar_sem_omitir_notas():
    motor = MotorFalso(httpx.ConnectError("x"))
    relatorio = rodar(*[nota() for _ in range(10)], motor=motor)
    assert len(motor.pedidos) == 3
    assert relatorio["resumo"]["situacoes"]["falha_tecnica"] == 20


def test_chave_recusada_interrompe():
    with pytest.raises(ConfiguracaoInvalida):
        rodar(nota(), motor=MotorFalso(ErroMotor(401, "x")))


def test_relatorio_reproduzivel_e_repeticao_avisada():
    notas = [*ler_entrada(TEXTO), nota()]
    um, dois = (json.dumps(rodar(*notas)) for _ in range(2))
    assert um == dois
    relatorio = json.loads(um)
    assert relatorio["resumo"]["documentos_repetidos"] == 1
    assert "DOCUMENTO_REPETIDO_NO_LOTE" in relatorio["itens"][-1]["avisos"]


@pytest.mark.parametrize("texto", [
    "{", "[]", "{}", TEXTO.replace('"contrato": "1.2"', '"contrato": "2.0"'), TEXTO.replace('"104.00"', '"1e2"'),
    TEXTO.replace('"104.00"', "104.00"), TEXTO.replace('"posicao": 2', '"posicao": 1'),
])
def test_entrada_fora_do_contrato_e_recusada(texto):
    with pytest.raises(EntradaInvalida, match="Linha 1"):
        ler_entrada(texto)


@pytest.mark.parametrize("extra", [{"uf": "rs"}, {"municipio": 1}, {"tolerancia": D("-1")}, {"tolerancia": D("NaN")}])
def test_parametros_invalidos(extra):
    with pytest.raises(EntradaInvalida):
        rodar(nota(), **extra)


def test_csv_tem_todas_as_linhas_e_nao_executa_formula():
    alvo = mudar(nota(), cbs_valor="100.00")
    alvo["arquivo"] = "=HYPERLINK(1)"
    linhas = list(csv.DictReader(io.StringIO(para_csv(rodar(alvo))), delimiter=";"))
    assert len(linhas) == 2
    assert linhas[0]["arquivo"] == "'=HYPERLINK(1)"
    assert (linhas[0]["cbs_valor_diferenca"], linhas[0]["campos_divergentes"]) == ("-4,00", "cbs_valor")


def test_cli(tmp_path, monkeypatch, capsys):
    entrada = tmp_path / "notas.jsonl"
    entrada.write_text(TEXTO, "utf-8")
    args = [str(entrada), "--uf", "RS", "--municipio", "4314902", "--json", str(tmp_path / "r.json"), "--csv",
            str(tmp_path / "r.csv")]
    monkeypatch.delenv("BRASILSTACK_CHAVE_API", raising=False)
    assert conferencia_cli.main(args) == 2

    def responder(request):
        operacao = json.loads(request.content, parse_float=D)
        if "itens" not in operacao:
            dados = {k: D(v) if k.startswith("v") else v for k, v in operacao.items()}
            falso = MotorFalso()
            return httpx.Response(200, json=(falso.base_calculo_nfse if "vServ" in dados else falso.base_calculo_nfe)(dados))
        for item in operacao["itens"]:
            item["baseCalculo"] = D(item["baseCalculo"])
        return httpx.Response(200, json=MotorFalso().calcular(operacao))

    monkeypatch.setenv("BRASILSTACK_CHAVE_API", "ficticia")
    cliente = httpx.Client(base_url="http://t", transport=httpx.MockTransport(responder))
    assert conferencia_cli.main(args, cliente=cliente) == 0
    assert json.loads((tmp_path / "r.json").read_text("utf-8"))["resumo"]["linhas"] == 5
    assert (tmp_path / "r.csv").read_bytes().startswith(b"\xef\xbb\xbf")
    assert "conferido: 5" in capsys.readouterr().out


@pytest.mark.parametrize("classificacao", ["010002", "221001", "620001"])
def test_regime_com_aliquota_propria_nao_usa_a_padrao(classificacao):
    motor = MotorFalso()
    linha, outra = rodar(mudar(nota(), cst=classificacao[:3], classificacao=classificacao), motor=motor)["itens"]
    assert (linha["situacao"], linha["motivo"]) == ("dado_insuficiente", "CASO_NAO_COBERTO")
    assert outra["situacao"] == "conferido"
    assert [i["numero"] for i in motor.pedidos[0]["itens"]] == [2]


EMISSAO = "2026-12-30T10:00:00-03:00"
SAIDA = "2027-01-02T08:00:00-03:00"


@pytest.mark.parametrize("campos, data, origem", [
    ({}, EMISSAO, "data_emissao"),
    ({"data_saida_entrada": SAIDA, "tipo_operacao": "1"}, SAIDA, "data_saida_entrada"),
    ({"data_saida_entrada": SAIDA, "tipo_operacao": "0"}, EMISSAO, "data_emissao"),
    ({"data_saida_entrada": SAIDA, "tipo_operacao": "1", "data_prevista_entrega": "2027-01-04"},
     "2027-01-04T10:00:00-03:00", "data_prevista_entrega"),
    ({"data_prevista_entrega": "2027-03-30"}, "2027-03-30T10:00:00-03:00", "data_prevista_entrega"),
])
def test_data_do_fornecimento_na_virada_do_ano(campos, data, origem):
    motor = MotorFalso()
    linha = rodar(documento(nota(), data_emissao=EMISSAO, **campos), motor=motor)["itens"][0]
    assert motor.pedidos[0]["dhFatoGerador"] == linha["data_fato_gerador"] == data
    assert (linha["data"], linha["origem_data"]) == (EMISSAO, origem)


@pytest.mark.parametrize("campos", [
    {"data_prevista_entrega": "2027-03-31"}, {"data_prevista_entrega": "2026-12-29"}, {"data_prevista_entrega": "2027-02-30"},
    {"data_saida_entrada": "2026-12-29T10:00:00-03:00", "tipo_operacao": "1"},
])
def test_data_fora_da_presuncao_e_insuficiente(campos):
    linha = rodar(documento(nota(), data_emissao=EMISSAO, **campos))["itens"][0]
    assert (linha["situacao"], linha["motivo"]) == ("dado_insuficiente", "DATA_AMBIGUA")


def test_base_confere_nas_notas_ficticias():
    motor = MotorFalso()
    relatorio = rodar(*ler_entrada(TEXTO), motor=motor)
    assert relatorio["resumo"]["bases"] == {"conferida": 5, "divergente": 0, "nao_verificada": 0}
    assert {d.get("tipoDocumento") for d in motor.bases} == {55, 65, None}


# Produto 1.000 + frete 50 - desconto 100 - ICMS 170 = 780
COMPONENTES = {"valor_frete": "50.00", "valor_desconto": "100.00", "icms_cst": "00", "icms_valor": "170.00"}


@pytest.mark.parametrize("base, situacao, causas", [
    ("780.00", "conferida", []),
    ("730.00", "divergente", ["VALOR_FRETE_NAO_SOMADO"]),
    ("950.00", "divergente", ["ICMS_VALOR_NAO_EXCLUIDO"]),
    ("880.00", "divergente", ["VALOR_DESCONTO_NAO_EXCLUIDO"]),
    ("1000.00", "divergente", ["BASE_IGUAL_AO_VALOR_BRUTO"]),
    ("781.00", "divergente", ["NAO_IDENTIFICADA"]),
])
def test_base_divergente(base, situacao, causas):
    cbs, ibs = (str((D(base) * D(p) / 100).quantize(D("0.01"), ROUND_HALF_EVEN)) for p in ("10.4", "0.05"))
    alvo = mudar(nota(), **COMPONENTES, base=base, cbs_valor=cbs, ibs_uf_valor=ibs, ibs_municipio_valor=ibs,
                 ibs_valor=str(2 * D(ibs)))
    linha = rodar(alvo)["itens"][0]
    assert linha["conferencia_base"] == {"situacao": situacao, "motivo": None}
    assert linha["situacao"] == ("conferido" if situacao == "conferida" else "divergente")
    assert (campo(linha, "base")["recalculado"], campo(linha, "base")["causas_possiveis"]) == ("780.00", causas)
    # O imposto está certo sobre a base informada: a divergência é só da base.
    assert [c["campo"] for c in linha["comparacao"] if c["divergente"]] == ([] if situacao == "conferida" else ["base"])


@pytest.mark.parametrize("valores, motivo", [
    ({"icms_cst": "60"}, "substituição"), ({"icms_cst": "90", "icms_st": "10.00"}, "substituição"),
    ({"icms_desonerado": "10.00"}, "desonerado"), ({"bem_usado": "1"}, "usado"), ({"compoe_total": "0"}, "total"),
    ({"cfop": "3102"}, "importação"),
])
def test_base_que_a_formula_nao_resolve_nao_e_verificada(valores, motivo):
    motor = MotorFalso()
    linha = rodar(mudar(nota(), **valores), motor=motor)["itens"][0]
    assert linha["situacao"] == "conferido"
    assert linha["conferencia_base"]["situacao"] == "nao_verificada" and motivo in linha["conferencia_base"]["motivo"]
    assert len(motor.bases) == 1  # só o outro item


def test_base_com_extracao_antiga_e_recusa():
    alvo = nota()
    alvo["itens"][0]["ausentes"].remove("issqn_valor")
    assert "1.2" in rodar(alvo)["itens"][0]["conferencia_base"]["motivo"]
    linha = rodar(nota(), motor=MotorFalso(erro_base=ErroMotor(422, "x")))["itens"][0]
    assert (linha["situacao"], linha["conferencia_base"]["situacao"]) == ("conferido", "nao_verificada")


@pytest.mark.parametrize("erro", [ErroMotor(503, "x"), httpx.ConnectError("x")])
def test_falha_no_servico_de_base_nao_sai_como_conferido(erro):
    linhas = rodar(nota(), motor=MotorFalso(erro_base=erro))["itens"]
    assert {(i["situacao"], i["motivo"]) for i in linhas} == {("falha_tecnica", "GATEWAY_INDISPONIVEL")}


def test_servico_de_base_fora_do_ar_para_de_ser_chamado():
    notas = [mudar(nota(), valor_bruto=f"{n}.00") for n in range(1, 11)]
    motor = MotorFalso(erro_base=httpx.ConnectError("x"))
    assert rodar(*notas, motor=motor)["resumo"]["situacoes"]["falha_tecnica"] == 20
    assert len(motor.bases) == 3


def test_base_repetida_nao_gera_novo_pedido():
    motor = MotorFalso()
    rodar(nota(), nota(), motor=motor)
    assert len(motor.bases) == 2
