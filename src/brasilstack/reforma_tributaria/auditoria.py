"""Histórico de cálculos por empresa (SQLite)."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import decimais

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS calculos (
    id TEXT PRIMARY KEY,
    empresa TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    status_http INTEGER NOT NULL,
    quantidade_itens INTEGER NOT NULL,
    operacao TEXT NOT NULL,
    resposta TEXT NOT NULL,
    avisos TEXT NOT NULL,
    versoes TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_calculos_empresa ON calculos (empresa, criado_em DESC);
"""


class Auditoria:
    def __init__(self, caminho: Path):
        self.caminho = Path(caminho)
        if str(caminho) != ":memory:":
            self.caminho.parent.mkdir(parents=True, exist_ok=True)
        self._conexao = sqlite3.connect(str(caminho), check_same_thread=False)
        self._conexao.row_factory = sqlite3.Row
        self._conexao.executescript(_ESQUEMA)
        colunas = {linha["name"] for linha in self._conexao.execute("PRAGMA table_info(calculos)")}
        if "versoes" not in colunas:  # banco criado antes do registro de versões
            with self._conexao:
                self._conexao.execute("ALTER TABLE calculos ADD COLUMN versoes TEXT NOT NULL DEFAULT '{}'")

    def fechar(self) -> None:
        self._conexao.close()

    def registrar(
        self,
        empresa: str,
        operacao: dict,
        resposta: Any,
        status_http: int,
        avisos: list[str],
        versoes: dict[str, str | None],
    ) -> str:
        identificador = str(uuid.uuid4())
        with self._conexao:
            self._conexao.execute(
                "INSERT INTO calculos (id, empresa, criado_em, status_http, quantidade_itens, operacao, resposta, avisos, "
                "versoes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    identificador,
                    empresa,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    status_http,
                    len(operacao.get("itens") or []),
                    decimais.escrever(operacao),
                    decimais.escrever(resposta),
                    decimais.escrever(avisos),
                    decimais.escrever(versoes),
                ),
            )
        return identificador

    def listar(self, empresa: str, limite: int = 50) -> list[dict]:
        linhas = self._conexao.execute(
            "SELECT id, criado_em, status_http, quantidade_itens FROM calculos "
            "WHERE empresa = ? ORDER BY criado_em DESC LIMIT ?",
            (empresa, limite),
        ).fetchall()
        return [dict(linha) for linha in linhas]

    def obter(self, empresa: str, identificador: str) -> dict | None:
        linha = self._conexao.execute(
            "SELECT * FROM calculos WHERE empresa = ? AND id = ?", (empresa, identificador)
        ).fetchone()
        if linha is None:
            return None
        registro = dict(linha)
        for campo in ("operacao", "resposta", "avisos", "versoes"):
            registro[campo] = decimais.ler(registro[campo])
        registro.pop("empresa")
        return registro
