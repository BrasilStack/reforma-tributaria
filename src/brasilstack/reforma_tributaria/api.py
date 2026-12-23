"""API REST multiempresa sobre a calculadora oficial da Receita Federal.

    uvicorn brasilstack.reforma_tributaria.api:app --port 8000
"""

# Sem `from __future__ import annotations`: o FastAPI precisa das anotações
# avaliadas para resolver a dependência `Empresa`, definida dentro de criar_app.
import asyncio
import re
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from . import __version__, decimais
from .aliquotas import ErroAliquotas, TabelaAliquotas
from .auditoria import Auditoria
from .auth import RegistroChaves
from .calculadora import CalculadoraIndisponivel, CalculadoraOficial
from .config import Config

_CAMINHO_DADOS_ABERTOS = re.compile(r"^[a-z0-9][a-z0-9\-/]{0,200}$")
_LIMITE_ITENS = 990  # limite de itens de uma NF-e


_CORPO_OBJETO = {
    "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object"}}}}
}


class RespostaDecimal(JSONResponse):
    """Resposta JSON que preserva os decimais exatos."""

    def render(self, content: Any) -> bytes:
        return decimais.escrever(content).encode()


async def corpo_decimal(request: Request) -> dict[str, Any]:
    """Lê o corpo sem converter números para float."""
    try:
        corpo = decimais.ler(await request.body())
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "Corpo JSON inválido.") from exc
    if not isinstance(corpo, dict):
        raise HTTPException(422, "O corpo deve ser um objeto JSON.")
    return corpo


Corpo = Annotated[dict[str, Any], Depends(corpo_decimal)]


def criar_app(
    config: Config | None = None,
    calculadora: CalculadoraOficial | None = None,
    tabela: TabelaAliquotas | None = None,
    auditoria: Auditoria | None = None,
) -> FastAPI:
    config = config or Config.do_ambiente()

    @asynccontextmanager
    async def ciclo_de_vida(app: FastAPI):
        app.state.calculadora = calculadora or CalculadoraOficial(config.calculadora_url, config.timeout_segundos)
        app.state.tabela = tabela or TabelaAliquotas.carregar(config.arquivo_aliquotas)
        app.state.auditoria = auditoria or Auditoria(config.banco_auditoria)
        app.state.chaves = RegistroChaves(config.arquivo_chaves)
        yield
        await app.state.calculadora.fechar()
        app.state.auditoria.fechar()

    app = FastAPI(
        title="BrasilStack Reforma Tributária",
        version=__version__,
        description=(
            "Cálculo de CBS, IBS e Imposto Seletivo sobre a calculadora oficial da Receita Federal. "
            "O corpo de `POST /v1/calculos` segue o formato da calculadora oficial (OperacaoInput). "
            "Autentique com o cabeçalho `X-API-Key`."
        ),
        lifespan=ciclo_de_vida,
    )

    @app.exception_handler(CalculadoraIndisponivel)
    async def _indisponivel(_: Request, exc: CalculadoraIndisponivel):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    def empresa_autenticada(
        request: Request,
        x_api_key: Annotated[str | None, Header()] = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> str:
        chave = x_api_key
        if not chave and authorization and authorization.lower().startswith("bearer "):
            chave = authorization[7:].strip()
        empresa = request.app.state.chaves.autenticar(chave)
        if empresa is None:
            raise HTTPException(status_code=401, detail="Chave de API ausente ou inválida.",
                                headers={"WWW-Authenticate": "Bearer"})
        return empresa

    Empresa = Annotated[str, Depends(empresa_autenticada)]

    @app.get("/saude", tags=["infra"])
    async def saude(request: Request):
        try:
            versao = await request.app.state.calculadora.dados_abertos("versao", {})
            calculadora_ok = versao.status == 200
            detalhe = versao.corpo if calculadora_ok else None
        except CalculadoraIndisponivel:
            calculadora_ok, detalhe = False, None
        return RespostaDecimal(
            status_code=200 if calculadora_ok else 503,
            content={"gateway": "ok", "calculadora": "ok" if calculadora_ok else "indisponivel",
                     "versao_calculadora": detalhe},
        )

    @app.post("/v1/calculos", tags=["cálculo"], openapi_extra=_CORPO_OBJETO)
    async def calcular(
        request: Request,
        empresa: Empresa,
        operacao: Corpo,
        aceitar_estimativas: bool = Query(False, description="Aceita alíquotas marcadas como estimativa na tabela."),
    ):
        """Calcula CBS, IBS e IS de uma operação, item a item.

        A partir de 2027, os itens sem `aliquotasNominais` recebem as alíquotas da
        tabela do gateway (ver `avisos`); sem alíquota cadastrada para o ano, retorna 422.
        Itens com erro voltam com `estadoItem = INCONSISTENCIA_ENTRADA` sem derrubar o restante.
        """
        itens = operacao.get("itens")
        if not isinstance(itens, list) or not itens:
            raise HTTPException(422, "Informe 'itens' com ao menos um item.")
        if len(itens) > _LIMITE_ITENS:
            raise HTTPException(422, f"Máximo de {_LIMITE_ITENS} itens por operação.")
        operacao.setdefault("id", uuid.uuid4().hex)
        operacao.setdefault("versao", "1.0.0")
        try:
            preenchido = request.app.state.tabela.preencher(operacao, aceitar_estimativas)
        except ErroAliquotas as exc:
            raise HTTPException(422, str(exc)) from exc

        resposta = await request.app.state.calculadora.calcular(preenchido.operacao)
        avisos = preenchido.avisos + resposta.avisos
        versoes = {
            "gateway": __version__,
            "calculadora": resposta.versao_aplicacao,
            "banco_calculadora": resposta.versao_banco,
            "tabela_aliquotas": request.app.state.tabela.versao,
        }
        id_calculo = await asyncio.to_thread(
            request.app.state.auditoria.registrar,
            empresa, preenchido.operacao, resposta.corpo, resposta.status, avisos, versoes,
        )
        conteudo = {
            "id_calculo": id_calculo,
            "aliquotas_estimadas": preenchido.estimativa,
            "avisos": avisos,
            "versoes": versoes,
            "resultado": resposta.corpo,
        }
        return RespostaDecimal(status_code=resposta.status, content=conteudo)

    @app.get("/v1/calculos", tags=["histórico"])
    async def listar_calculos(request: Request, empresa: Empresa, limite: int = Query(50, ge=1, le=500)):
        return await asyncio.to_thread(request.app.state.auditoria.listar, empresa, limite)

    @app.get("/v1/calculos/{id_calculo}", tags=["histórico"])
    async def obter_calculo(request: Request, empresa: Empresa, id_calculo: str):
        registro = await asyncio.to_thread(request.app.state.auditoria.obter, empresa, id_calculo)
        if registro is None:
            raise HTTPException(404, "Cálculo não encontrado.")
        return RespostaDecimal(registro)

    async def _repassar(resposta) -> RespostaDecimal:
        return RespostaDecimal(status_code=resposta.status, content=resposta.corpo)

    @app.post("/v1/base-calculo/nfe", tags=["base de cálculo"], openapi_extra=_CORPO_OBJETO)
    async def base_calculo_nfe(request: Request, _: Empresa, dados: Corpo):
        """Base de cálculo unificada para NF-e/NFC-e (componentes da nota → bases do RG, IS e SN)."""
        return await _repassar(await request.app.state.calculadora.base_calculo(dados))

    @app.post("/v1/base-calculo/nfse", tags=["base de cálculo"], openapi_extra=_CORPO_OBJETO)
    async def base_calculo_nfse(request: Request, _: Empresa, dados: Corpo):
        return await _repassar(await request.app.state.calculadora.base_calculo(dados, nfse=True))

    @app.get("/v1/dados-abertos/{caminho:path}", tags=["consultas"])
    async def dados_abertos(request: Request, _: Empresa, caminho: str):
        """Consultas às tabelas oficiais: cClassTrib, CST, NCM, NBS, fundamentação legal, alíquotas."""
        if not _CAMINHO_DADOS_ABERTOS.match(caminho) or ".." in caminho:
            raise HTTPException(400, "Caminho inválido.")
        params = dict(request.query_params)
        return await _repassar(await request.app.state.calculadora.dados_abertos(caminho, params))

    return app


def __getattr__(nome: str):
    # `uvicorn brasilstack.reforma_tributaria.api:app` cria o app sob demanda, lendo o ambiente.
    if nome == "app":
        global app
        app = criar_app()
        return app
    raise AttributeError(nome)
