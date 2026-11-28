"""Persistência dos pedidos e da trilha de auditoria.

Cada pedido é guardado como um documento JSON em um SQLite (`var/esteira-pedidos.db`).
Persistir em disco é o que faz a pendência e a trilha sobreviverem a um reinício
da API (Garantia 2 e trilha de auditoria). O avaliador processa um pedido por
vez, então um armazenamento simples por documento basta.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from esteira.config import caminho_pedidos


def agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class RepositorioPedidos:
    def __init__(self, caminho: str | None = None) -> None:
        self._caminho = str(caminho or caminho_pedidos())
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._caminho, check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS pedidos (id TEXT PRIMARY KEY, dados TEXT NOT NULL)"
        )
        self._conn.commit()

    def salvar(self, pedido: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO pedidos (id, dados) VALUES (?, ?) "
                "ON CONFLICT(id) DO UPDATE SET dados = excluded.dados",
                (pedido["pedido_id"], json.dumps(pedido, ensure_ascii=False)),
            )
            self._conn.commit()

    def obter(self, pedido_id: str) -> dict[str, Any] | None:
        with self._lock:
            linha = self._conn.execute(
                "SELECT dados FROM pedidos WHERE id = ?", (pedido_id,)
            ).fetchone()
        return json.loads(linha[0]) if linha else None

    def fechar(self) -> None:
        self._conn.close()


def novo_pedido(pedido_id: str, texto: str) -> dict[str, Any]:
    """Cria o documento inicial de um pedido."""
    return {
        "pedido_id": pedido_id,
        "texto": texto,
        "situacao": "aguardando_resposta",
        "pendencia": None,
        "pedido": None,
        "acessos": {"criados": [], "revogados": []},
        "trilha": [],
        # Campos internos de orquestração (não fazem parte do contrato público).
        "_sessao_id": None,
        "_fc_pendente": None,
        "_resolvido": None,
        "_fase": "aberto",
    }


def registrar_trilha(pedido: dict[str, Any], etapa: str, detalhe: Any) -> None:
    """Acrescenta um item à trilha: horário, etapa e detalhe."""
    pedido["trilha"].append({"horario": agora_iso(), "etapa": etapa, "detalhe": detalhe})


def visao_publica(pedido: dict[str, Any]) -> dict[str, Any]:
    """Objeto do contrato da API (sem os campos internos com prefixo '_')."""
    return {
        "pedido_id": pedido["pedido_id"],
        "situacao": pedido["situacao"],
        "pendencia": pedido["pendencia"],
        "pedido": pedido["pedido"],
        "acessos": pedido["acessos"],
    }
