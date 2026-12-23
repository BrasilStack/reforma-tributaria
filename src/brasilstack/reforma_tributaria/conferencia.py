"""Conferência em lote: IBS e CBS informados na nota contra o recálculo oficial.

A entrada é o contrato ``documento-extraido`` 1.x do repositório ``fiscal``
(``brasilstack-fiscal --extrair *.xml > notas.jsonl``). Todo item recebe uma situação:

* ``conferido``: informado e recalculado coincidem, dentro da tolerância;
* ``divergente``: não coincidem;
* ``dado_insuficiente``: a nota não permite concluir ou o caso não é coberto;
* ``falha_tecnica``: o cálculo não respondeu; repetir.

Experimental. O recálculo do tributo parte da base informada; a base é conferida à parte.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import httpx

from . import decimais
from .aliquotas import regime_com_aliquota_propria
from .base import DECIMAIS, ServicoBase
from .sdk import ErroMotor, MotorTributario

VERSAO_CONTRATO = "1.2"
SITUACOES = ("conferido", "divergente", "dado_insuficiente", "falha_tecnica")
AVISO = ("Relatório experimental, sem revisão contábil. Confere a base só quando os valores da nota bastam e não confere "
         "a classificação. Não atesta conformidade.")
SITUACOES_BASE = ("conferida", "divergente", "nao_verificada")
MAXIMO_DOCUMENTOS = 1000
_FALHAS_SEGUIDAS = 3
_PRAZO_PREVISAO = 90  # dias, Decreto 12.955/2026, art. 11, § 10
_CENTAVO = Decimal("0.01")
_ESFERAS = {
    "cbs": ("gCBS", "pCBS", "vCBS", "cbs"),
    "ibs_uf": ("gIBSUF", "pIBSUF", "vIBSUF", "ibsUF"),
    "ibs_municipio": ("gIBSMun", "pIBSMun", "vIBSMun", "ibsMun"),
}
_VALORES = ("cbs_valor", "ibs_uf_valor", "ibs_municipio_valor", "ibs_valor")


class EntradaInvalida(ValueError):
    """A entrada não segue o contrato esperado; nada é conferido."""


class ConfiguracaoInvalida(RuntimeError):
    """Chave ou endereço do gateway recusado; repetir por nota não resolveria."""


def ler_entrada(texto: str) -> list[dict[str, Any]]:
    """Lê JSON Lines gerado por ``brasilstack-fiscal --extrair``."""
    notas = []
    for n, linha in enumerate(texto.splitlines(), 1):
        if not linha.strip():
            continue
        try:
            nota = decimais.ler(linha)
            _validar_nota(nota)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise EntradaInvalida(f"Linha {n}: não segue o contrato documento-extraido 1.x.") from exc
        notas.append(nota)
    return notas


def _validar_nota(nota: dict[str, Any]) -> None:
    if not re.fullmatch(r"1\.\d+", nota["contrato"]) or not re.fullmatch(r"[0-9a-f]{64}", nota["sha256"]):
        raise ValueError
    if nota["moeda"] != "BRL" or not isinstance(nota["validacao"]["situacao"], str):
        raise ValueError
    trechos = [*nota["itens"], *([nota["documento"]] if nota["documento"] is not None else [])]
    if nota["itens"] and nota["documento"] is None:
        raise ValueError
    for trecho in trechos:
        if not isinstance(trecho["ilegiveis"], dict) or not isinstance(trecho["ausentes"], list):
            raise ValueError
        for campo in trecho["campos"].values():
            if not isinstance(campo["valor"], str) or not isinstance(campo["caminho"], str):
                raise ValueError
    for item in nota["itens"]:
        if type(item["posicao"]) is not int or not isinstance(item["nao_mapeados"], list):
            raise ValueError
        for nome, campo in item["campos"].items():
            if nome == "base" or nome in DECIMAIS or nome.startswith(("cbs_", "ibs_")):
                if not re.fullmatch(r"\d{1,15}(\.\d{1,10})?", campo["valor"], re.ASCII):
                    raise ValueError
    if len({i["posicao"] for i in nota["itens"]}) != len(nota["itens"]):
        raise ValueError


def conferir(
    notas: Iterable[dict[str, Any]],
    motor: MotorTributario,
    *,
    uf: str,
    municipio: int,
    tolerancia: Decimal = Decimal("0"),
) -> dict[str, Any]:
    """Confere as notas e devolve o relatório.

    ``uf`` e ``municipio`` (código IBGE) valem para o lote inteiro e são escolha de
    quem confere: a nota traz mais de um município e este módulo não decide qual usar.
    """
    notas = list(notas)
    if len(notas) > MAXIMO_DOCUMENTOS:
        raise EntradaInvalida(f"Máximo de {MAXIMO_DOCUMENTOS} documentos por lote.")
    if not re.fullmatch(r"[A-Z]{2}", uf) or not re.fullmatch(r"\d{7}", str(municipio)):
        raise EntradaInvalida("Informe a UF com duas letras e o município com o código IBGE de 7 dígitos.")
    if not tolerancia.is_finite() or tolerancia < 0:
        raise EntradaInvalida("A tolerância deve ser zero ou positiva.")

    linhas: list[dict[str, Any]] = []
    versoes: list[dict[str, Any]] = []
    avisos: list[str] = []
    vistos: Counter[str] = Counter()
    falhas = 0
    servico_base = ServicoBase(motor)
    for nota in notas:
        vistos[nota["sha256"]] += 1
        # Com o gateway fora do ar, não espera o tempo limite de cada nota restante.
        novas = _conferir_nota(nota, None if falhas >= _FALHAS_SEGUIDAS else motor, uf, int(municipio), tolerancia,
                               versoes, avisos, servico_base)
        motivos = {linha["motivo"] for linha in novas}
        falhas = falhas + 1 if "GATEWAY_INDISPONIVEL" in motivos else falhas if not novas[0]["_enviada"] else 0
        for linha in novas:
            del linha["_enviada"]
            if vistos[nota["sha256"]] > 1:
                linha["avisos"].append("DOCUMENTO_REPETIDO_NO_LOTE")
            linhas.append(linha)

    contagem = Counter(linha["situacao"] for linha in linhas)
    bases = Counter(linha["conferencia_base"]["situacao"] for linha in linhas if linha["conferencia_base"])
    diferencas = {}
    for campo in ("cbs_valor", "ibs_valor"):
        valores = [Decimal(c["diferenca"]) for linha in linhas if linha["situacao"] == "divergente"
                   for c in linha["comparacao"] if c["campo"] == campo and c["diferenca"] is not None]
        diferencas[campo] = {"informado_a_mais": str(sum((v for v in valores if v > 0), Decimal("0.00"))),
                             "informado_a_menos": str(-sum((v for v in valores if v < 0), Decimal("0.00")))}
    return {
        "contrato": VERSAO_CONTRATO,
        "aviso": AVISO,
        "parametros": {"uf": uf, "municipio": int(municipio), "tolerancia": str(tolerancia)},
        "versoes": versoes,
        "avisos_do_calculo": avisos,
        "resumo": {
            "documentos": len(notas),
            "documentos_repetidos": len(notas) - len(vistos),
            "linhas": len(linhas),
            "situacoes": {s: contagem[s] for s in SITUACOES},
            "bases": {s: bases[s] for s in SITUACOES_BASE},
            "diferencas": diferencas,
        },
        "itens": linhas,
    }


def _conferir_nota(nota, motor, uf, municipio, tolerancia, versoes, avisos, servico_base) -> list[dict[str, Any]]:
    doc = {k: v["valor"] for k, v in (nota["documento"] or {"campos": {}})["campos"].items()}
    base = {"arquivo": nota.get("arquivo"), "sha256": nota["sha256"], "tipo": nota["validacao"].get("tipo"),
            "serie": doc.get("serie"), "numero": doc.get("numero"), "data": doc.get("data_emissao"),
            "data_fato_gerador": None, "origem_data": None}

    def nova(item=None, situacao="dado_insuficiente", motivo=None, detalhe=None):
        campos = item["campos"] if item else {}
        valor = lambda nome: campos[nome]["valor"] if nome in campos else None  # noqa: E731
        return {**base, "posicao": item["posicao"] if item else None, "codigo": valor("ncm") or valor("nbs"),
                "cst": valor("cst"), "classificacao": valor("classificacao"), "base": valor("base"),
                "situacao": situacao, "motivo": motivo, "detalhe": detalhe, "comparacao": [], "fundamento": {},
                "conferencia_base": None, "avisos": []}

    if not nota["itens"]:
        # Uma linha representa a nota inteira, para ela não sumir do total.
        problemas = nota["validacao"].get("problemas", []) + nota.get("problemas", [])
        detalhe = ", ".join(dict.fromkeys(p["codigo"] for p in problemas))
        return [{**nova(None, motivo="DOCUMENTO_NAO_LIDO", detalhe=detalhe), "_enviada": False}]

    linhas, enviar = [], []
    motivo_nota = _impedimento_nota(nota, doc)
    if motivo_nota is None:
        try:
            base["data_fato_gerador"], base["origem_data"] = _data_fornecimento(doc)
        except ValueError as exc:
            motivo_nota = "DATA_AMBIGUA", str(exc)
    for item in nota["itens"]:
        motivo, detalhe = motivo_nota or _impedimento_item(item) or (None, None)
        linha = nova(item, motivo=motivo, detalhe=detalhe)
        if nota["validacao"]["situacao"] != "valido":
            linha["avisos"].append("ESTRUTURA_INVALIDA_NO_ESQUEMA")
        if doc.get("ambiente") == "2":
            linha["avisos"].append("NOTA_DE_HOMOLOGACAO")
        linhas.append(linha)
        if motivo is None:
            enviar.append((item, linha))
    for linha in linhas:
        linha["_enviada"] = bool(enviar)
    if not enviar:
        return linhas
    if motor is None:
        for _, linha in enviar:
            linha.update(situacao="falha_tecnica", motivo="GATEWAY_INDISPONIVEL", detalhe="não tentado após falhas seguidas")
        return linhas

    operacao = {"id": f"conf-{nota['sha256'][:32]}", "dhFatoGerador": base["data_fato_gerador"], "uf": uf, "municipio": municipio,
                "itens": [_item_calculo(item) for item, _ in enviar]}
    try:
        resposta = motor.calcular(operacao)
        objetos = {o["nObj"]: o for o in resposta["resultado"]["objetos"]}
        novas_versoes, novos_avisos = resposta["versoes"], resposta["avisos"]
    except ErroMotor as exc:
        if exc.status in (401, 403, 404):
            raise ConfiguracaoInvalida(f"O gateway recusou o acesso (HTTP {exc.status}).") from exc
        for _, linha in enviar:
            if exc.status == 422:
                linha.update(motivo="CALCULO_RECUSADO", detalhe=str(exc.detalhe))
            else:
                linha.update(situacao="falha_tecnica", motivo="GATEWAY_INDISPONIVEL", detalhe=f"HTTP {exc.status}")
        return linhas
    except (httpx.HTTPError, KeyError, TypeError) as exc:
        for _, linha in enviar:
            linha.update(situacao="falha_tecnica", motivo="GATEWAY_INDISPONIVEL", detalhe=type(exc).__name__)
        return linhas

    if novas_versoes not in versoes:
        versoes.append(novas_versoes)
    for aviso in novos_avisos:
        # O aviso da tabela lista números de item, que variam por nota.
        aviso = re.sub(r" nos itens [\d, ]+\.", ".", aviso)
        if aviso not in avisos:
            avisos.append(aviso)
    for item, linha in enviar:
        try:
            _avaliar(item, objetos.get(item["posicao"]), linha, tolerancia)
        except (KeyError, TypeError, InvalidOperation):
            linha.update(situacao="falha_tecnica", motivo="RESPOSTA_INESPERADA", detalhe=None, comparacao=[])
            continue
        if linha["comparacao"]:
            _avaliar_base(item, linha, servico_base, tolerancia)
    return linhas


def _impedimento_nota(nota, doc) -> tuple[str, str | None] | None:
    ilegiveis = sorted({"data_emissao", "data_saida_entrada", "data_prevista_entrega", "tipo_operacao", "finalidade", "competencia", "regime_emitente", "situacao_simples",
                        "compra_publica_ente"} & set(nota["documento"]["ilegiveis"]))
    if ilegiveis:
        return "CAMPO_ILEGIVEL", ", ".join(ilegiveis)
    try:
        ano = datetime.fromisoformat(doc["data_emissao"]).year
    except (KeyError, ValueError):
        return "CAMPO_AUSENTE", "data_emissao"
    if doc.get("competencia") and doc["competencia"][:4] != str(ano):
        return "DATA_AMBIGUA", "emissão e competência em anos diferentes"
    nfse = nota["validacao"]["tipo"] == "nfse"
    regime = "situacao_simples" if nfse else "regime_emitente"
    if regime not in doc or "finalidade" not in doc:
        return "CAMPO_AUSENTE", regime if regime not in doc else "finalidade"
    if doc[regime] != ("1" if nfse else "3"):
        return "CASO_NAO_COBERTO", "emitente do Simples Nacional"
    if doc["finalidade"] != ("0" if nfse else "1"):
        return "CASO_NAO_COBERTO", "finalidade diferente de nota normal"
    if "compra_publica_ente" in doc:
        return "CASO_NAO_COBERTO", "compra pública"
    return None


def _data_fornecimento(doc) -> tuple[str, str]:
    """Data presumida do fornecimento e o campo de onde ela saiu.

    Bens: previsão de entrega, depois saída, depois emissão (Decreto 12.955/2026, art. 11, §§ 8º a 10,
    na redação do Decreto 13.194/2026). A presunção admite prova em contrário, que não está na nota.
    A NFS-e não traz as duas primeiras e fica com a emissão.
    """
    emissao = doc["data_emissao"]
    prevista = doc.get("data_prevista_entrega")
    if prevista:
        dias = (date.fromisoformat(prevista[:10]) - date.fromisoformat(emissao[:10])).days
        if not 0 <= dias <= _PRAZO_PREVISAO:
            raise ValueError(f"previsão de entrega fora do prazo de {_PRAZO_PREVISAO} dias da emissão")
        # Só o dia é informado; o horário e o fuso são os da emissão.
        return prevista[:10] + emissao[10:], "data_prevista_entrega"
    saida = doc.get("data_saida_entrada")
    if saida and doc.get("tipo_operacao") == "1":
        if datetime.fromisoformat(saida).date() < datetime.fromisoformat(emissao).date():
            raise ValueError("saída anterior à emissão")
        return saida, "data_saida_entrada"
    return emissao, "data_emissao"


def _impedimento_item(item) -> tuple[str, str | None] | None:
    campos = item["campos"]
    if item["nao_mapeados"]:
        return "GRUPO_NAO_COBERTO", ", ".join(caminho.rsplit("/", 1)[-1] for caminho in item["nao_mapeados"])
    if item["ilegiveis"]:
        return "CAMPO_ILEGIVEL", ", ".join(sorted(item["ilegiveis"]))
    faltam = [c for c in ("cst", "classificacao") if c not in campos]
    if faltam:
        return "CAMPO_AUSENTE", ", ".join(faltam)
    regime = regime_com_aliquota_propria(campos["classificacao"]["valor"])
    if regime:
        return "CASO_NAO_COBERTO", f"alíquota própria: {regime}"
    if "ncm" not in campos and "nbs" not in campos:
        return "CAMPO_AUSENTE", "ncm ou nbs"
    if any(c in campos for c in ("base", *_VALORES)):
        faltam = [c for c in ("base", *_VALORES, *(f"{e}_aliquota" for e in _ESFERAS)) if c not in campos]
        if faltam:
            return "CAMPO_AUSENTE", ", ".join(faltam)
    for nome, campo in campos.items():
        if "_diferimento_" in nome or "_devolucao_" in nome:
            if Decimal(campo["valor"]):
                return "CASO_NAO_COBERTO", "diferimento ou devolução de tributo"
    return None


def _item_calculo(item) -> dict[str, Any]:
    campos = {k: v["valor"] for k, v in item["campos"].items()}
    # Sem base informada, zero serve só para descobrir se a classificação tem tributo.
    dados = {"numero": item["posicao"], "cst": campos["cst"], "cClassTrib": campos["classificacao"],
             "baseCalculo": Decimal(campos.get("base", "0.00"))}
    dados["ncm" if "ncm" in campos else "nbs"] = campos.get("ncm") or campos["nbs"]
    if "quantidade" in campos and "unidade" in campos:
        dados.update(quantidade=Decimal(campos["quantidade"]), unidade=campos["unidade"])
    return dados


def _avaliar(item, objeto, linha, tolerancia) -> None:
    if objeto is None:
        linha.update(situacao="falha_tecnica", motivo="ITEM_SEM_RESPOSTA")
        return
    estado = objeto["estadoItem"]
    if estado not in ("CALCULADO", "CALCULO_SIMULADO"):
        erros = "; ".join(f"{e.get('code')}: {e.get('detail') or e.get('title')}" for e in objeto.get("erros") or [])
        if estado in ("INCONSISTENCIA_ENTRADA", "NAO_IMPLEMENTADO"):
            motivo = "RECUSADO_PELA_CALCULADORA" if estado == "INCONSISTENCIA_ENTRADA" else "NAO_IMPLEMENTADO_NA_CALCULADORA"
            linha.update(motivo=motivo, detalhe=erros or None)
        else:
            linha.update(situacao="falha_tecnica", motivo="FALHA_NA_CALCULADORA", detalhe=erros or None)
        return

    tributo = objeto["tribCalc"]["IBSCBS"]
    memoria = tributo.get("memoriaCalculo") or {}
    linha["fundamento"] = {nome: memoria.get(chave) for nome, (*_, chave) in _ESFERAS.items()}
    grupo = tributo.get("gIBSCBS")
    campos = item["campos"]
    if grupo is None:
        if "base" not in campos:
            linha.update(situacao="conferido", motivo="SEM_TRIBUTO_NA_NOTA_E_NO_CALCULO")
            return
        # Sem grupo no recálculo não há valor a comparar; só o que a nota destacou.
        linha["comparacao"] = [
            _campo(campos, nome, None, bool(Decimal(campos[nome]["valor"])), ["CLASSIFICACAO_SEM_TRIBUTO"]) for nome in _VALORES]
    elif "base" not in campos:
        linha.update(motivo="CAMPO_AUSENTE", detalhe="base e valores; a classificação informada tem tributo")
        return
    else:
        linha["comparacao"] = _comparar(campos, grupo, tolerancia)
    linha["situacao"] = "divergente" if any(c["divergente"] for c in linha["comparacao"]) else "conferido"


def _avaliar_base(item, linha, servico_base, tolerancia) -> None:
    ano = datetime.fromisoformat(linha["data_fato_gerador"]).year
    try:
        base = servico_base.conferir(item, linha["tipo"], ano, tolerancia)
    except ErroMotor as exc:
        if exc.status in (401, 403, 404):
            raise ConfiguracaoInvalida(f"O gateway recusou o acesso (HTTP {exc.status}).") from exc
        linha.update(situacao="falha_tecnica", motivo="GATEWAY_INDISPONIVEL", detalhe=f"base: HTTP {exc.status}", comparacao=[])
        return
    except (httpx.HTTPError, KeyError, TypeError, InvalidOperation) as exc:
        linha.update(situacao="falha_tecnica", motivo="GATEWAY_INDISPONIVEL", detalhe=f"base: {type(exc).__name__}", comparacao=[])
        return
    linha["conferencia_base"] = {"situacao": base["situacao"], "motivo": base["motivo"]}
    if base["esperada"] is not None:
        divergente = base["situacao"] == "divergente"
        linha["comparacao"].append(_campo(item["campos"], "base", base["esperada"], divergente, base["causas"]))
        if divergente:
            linha["situacao"] = "divergente"


def _comparar(campos, grupo, tolerancia) -> list[dict[str, Any]]:
    informado = {k: Decimal(v["valor"]) for k, v in campos.items() if k == "base" or k.startswith(("cbs_", "ibs_"))}
    base = informado["base"]
    if Decimal(grupo["vBC"]) != base:
        raise KeyError("vBC")
    comparacao, valores_ok = [], True
    for esfera, (chave, p, v, _) in _ESFERAS.items():
        dados = grupo[chave]
        aliquota, valor = Decimal(dados[p]), Decimal(dados[v])
        reducao = Decimal(dados["gRed"]["pRedAliq"]) if dados.get("gRed") else Decimal("0")
        # A resposta publica a efetiva com 2 casas; a regra da calculadora usa 4.
        efetiva = (aliquota * (100 - reducao) / 100).quantize(Decimal("0.0001"), ROUND_HALF_EVEN)
        inf = {k: informado.get(f"{esfera}_{k}") for k in ("aliquota", "reducao", "aliquota_efetiva", "valor")}

        difere_valor = abs(inf["valor"] - valor) > tolerancia
        valores_ok = valores_ok and inf["valor"] == valor
        causas = _causas(base, inf, aliquota, reducao, efetiva) if difere_valor else []
        comparacao.append(_campo(campos, f"{esfera}_valor", valor, difere_valor, causas))
        comparacao.append(_campo(campos, f"{esfera}_aliquota", aliquota, not _mesma(inf["aliquota"], aliquota), []))
        # Redução só é exigida quando existe em um dos lados.
        if reducao or inf["reducao"]:
            comparacao.append(_campo(campos, f"{esfera}_reducao", reducao, not _mesma(inf["reducao"], reducao), []))
        if reducao or inf["aliquota_efetiva"] is not None:
            comparacao.append(
                _campo(campos, f"{esfera}_aliquota_efetiva", efetiva, not _mesma(inf["aliquota_efetiva"], efetiva), []))
    ibs = Decimal(grupo["vIBS"])
    difere = abs(informado["ibs_valor"] - ibs) > tolerancia
    causas = []
    if difere:
        partes = informado["ibs_uf_valor"] + informado["ibs_municipio_valor"]
        if informado["ibs_valor"] != partes:
            causas = ["TOTAL_DO_IBS_DIFERE_DA_SOMA"]
        elif not valores_ok:
            causas = ["REFLEXO_DAS_PARCELAS_DO_IBS"]
    comparacao.append(_campo(campos, "ibs_valor", ibs, difere, causas))
    return comparacao


def _causas(base, inf, aliquota, reducao, efetiva) -> list[str]:
    """Só aponta causa que reproduz o valor informado. Mais de uma pode servir."""
    def produz(percentual) -> bool:
        exato = base * percentual / 100
        return inf["valor"] in {exato.quantize(_CENTAVO, modo) for modo in (ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_DOWN)}

    causas = []
    if produz(efetiva):
        causas.append("ARREDONDAMENTO")
    if reducao and produz(aliquota):
        causas.append("REDUCAO_NAO_APLICADA")
    usada = inf["aliquota_efetiva"] if inf["aliquota_efetiva"] is not None else inf["aliquota"]
    if usada is not None and usada != efetiva and produz(usada):
        if not _mesma(inf["aliquota"], aliquota):
            causas.append("ALIQUOTA_DIFERENTE")
        elif not _mesma(inf["reducao"] or Decimal("0"), reducao) and "REDUCAO_NAO_APLICADA" not in causas:
            causas.append("REDUCAO_DIFERENTE")
    return causas or ["NAO_IDENTIFICADA"]


def _mesma(informada: Decimal | None, calculada: Decimal) -> bool:
    """Compara percentuais na precisão informada: a NFS-e só aceita 2 casas."""
    if informada is None:
        return False
    if informada == calculada:
        return True
    casas = -informada.as_tuple().exponent
    return casas >= 2 and abs(informada - calculada) < Decimal(1).scaleb(-casas)


def _campo(campos, nome, recalculado, divergente, causas) -> dict[str, Any]:
    lido = campos.get(nome)
    return {
        "campo": nome,
        "informado": lido["valor"] if lido else None,
        "recalculado": None if recalculado is None else str(recalculado),
        "diferenca": str(Decimal(lido["valor"]) - (recalculado or Decimal("0.00"))) if lido else None,
        "divergente": divergente,
        "causas_possiveis": causas if divergente else [],
        "caminho": lido["caminho"] if lido else None,
        "linha": lido["linha"] if lido else None,
    }


_COLUNAS = ("arquivo", "sha256", "tipo", "serie", "numero", "data", "data_fato_gerador", "origem_data", "posicao", "codigo", "cst", "classificacao", "base",
            "situacao", "motivo", "detalhe")


def para_csv(relatorio: dict[str, Any]) -> str:
    """Uma linha por item, com ``;`` e vírgula decimal, para abrir em planilha no Brasil."""
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    escritor.writerow([*_COLUNAS, *(f"{c}_{p}" for c in _VALORES for p in ("informado", "recalculado", "diferenca")),
                       "conferencia_base", "motivo_base", "base_esperada", "base_diferenca", "campos_divergentes", "causas_possiveis", "avisos", "fundamento_cbs", "versoes", "aviso"])
    versoes = " | ".join(" ".join(f"{k}={v}" for k, v in sorted(v.items())) for v in relatorio["versoes"])
    for item in relatorio["itens"]:
        por_campo = {c["campo"]: c for c in item["comparacao"]}
        numeros = [_virgula(por_campo.get(c, {}).get(p)) for c in _VALORES for p in ("informado", "recalculado", "diferenca")]
        base = item["conferencia_base"] or {}
        divergentes = [c for c in item["comparacao"] if c["divergente"]]
        causas = dict.fromkeys(x for c in divergentes for x in c["causas_possiveis"])
        escritor.writerow([
            # colunas na ordem do cabeçalho
            *(_virgula(item["base"]) if c == "base" else _texto(item[c]) for c in _COLUNAS), *numeros,
            base.get("situacao", ""), base.get("motivo") or "", _virgula(por_campo.get("base", {}).get("recalculado")),
            _virgula(por_campo.get("base", {}).get("diferenca")),
            ", ".join(c["campo"] for c in divergentes), ", ".join(causas), ", ".join(item["avisos"]),
            _texto(item["fundamento"].get("cbs")), _texto(versoes), relatorio["aviso"]])
    return saida.getvalue()


def _virgula(valor: str | None) -> str:
    return "" if valor is None else valor.replace(".", ",")


def _texto(valor: Any) -> str:
    texto = "" if valor is None else str(valor)
    # Evita que a planilha execute como fórmula um nome de arquivo ou detalhe.
    return "'" + texto if texto[:1] in ("=", "+", "-", "@", "\t", "\r") else texto
