"""Cliente do diretório da Nimbus — sempre via MCP, nunca lendo o arquivo.

Abre uma sessão MCP streamable-http em `NIMBUS_MCP_URL` e chama as ferramentas
`listar_times`, `consultar_time`, `listar_cargos` e `consultar_colaborador`.
Cada chamada deixa rastro em `var/diretorio-consultas.log` (feito pelo servidor).

Resolvemos cargo e nível no nosso código (normalizando acentos/caixa) a partir
do que o MCP lista; o time e o colaborador são resolvidos pelas ferramentas do
próprio MCP, que já normalizam.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from esteira.config import URL_MCP


def normalizar(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", (texto or "").strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


class Diretorio:
    """Fachada assíncrona sobre o servidor MCP do diretório."""

    def __init__(self, url: str = URL_MCP) -> None:
        self._url = url

    async def _chamar(self, ferramenta: str, argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        async with streamablehttp_client(self._url) as (ler, escrever, _):
            async with ClientSession(ler, escrever) as sessao:
                await sessao.initialize()
                resultado = await sessao.call_tool(ferramenta, argumentos or {})
        return _conteudo_estruturado(resultado)

    async def listar_times(self) -> list[dict[str, Any]]:
        dados = await self._chamar("listar_times")
        return dados.get("times", [])

    async def consultar_time(self, nome_ou_id: str) -> dict[str, Any]:
        return await self._chamar("consultar_time", {"nome_ou_id": nome_ou_id})

    async def listar_cargos(self) -> dict[str, Any]:
        return await self._chamar("listar_cargos")

    async def consultar_colaborador(self, nome_ou_email: str) -> dict[str, Any]:
        return await self._chamar("consultar_colaborador", {"nome_ou_email": nome_ou_email})

    # --- Resolução de cargo e nível (no nosso código, mas a partir do MCP) ---

    async def resolver_cargo(self, texto: str) -> str | None:
        """Casa texto livre com um id de cargo, sempre conferido na lista do MCP.

        Aceita o id/nome exatos e também flexões comuns ("engenheira de
        software", "analista de produto"). O candidato só é aceito se existir
        entre os cargos que o diretório devolve.
        """
        if not texto:
            return None
        cargos = {c["id"] for c in (await self.listar_cargos()).get("cargos", [])}
        alvo = normalizar(texto)
        # Exato por id ou nome.
        for cargo in cargos:
            if alvo == cargo.replace("-", " ") or alvo == cargo:
                return cargo
        # Flexões/sinônimos, com ids confirmados contra o diretório.
        candidato: str | None = None
        if "produto" in alvo:
            candidato = "analista-de-produto"
        elif "dados" in alvo and ("engenhei" in alvo or "eng" in alvo):
            candidato = "engenheiro-de-dados"
        elif "software" in alvo or "engenhei" in alvo:
            candidato = "engenheiro-de-software"
        return candidato if candidato in cargos else None

    async def resolver_nivel(self, texto: str) -> str | None:
        """Casa texto livre com um nível válido, conferido na lista do MCP."""
        if not texto:
            return None
        niveis = set((await self.listar_cargos()).get("niveis", []))
        alvo = normalizar(texto)
        candidato: str | None = None
        if "junior" in alvo or alvo == "jr":
            candidato = "junior"
        elif "plen" in alvo or alvo == "pl":
            candidato = "pleno"
        elif "senior" in alvo or alvo == "sr":
            candidato = "senior"
        return candidato if candidato in niveis else None


def _conteudo_estruturado(resultado: Any) -> dict[str, Any]:
    """Extrai o dict de saída de um CallToolResult do MCP."""
    estruturado = getattr(resultado, "structuredContent", None)
    if isinstance(estruturado, dict):
        # FastMCP embrulha retornos não-dict em {"result": ...}; aqui são dicts.
        return estruturado
    # Fallback: primeiro bloco de texto como JSON.
    import json

    for bloco in getattr(resultado, "content", []) or []:
        texto = getattr(bloco, "text", None)
        if texto:
            try:
                return json.loads(texto)
            except ValueError:
                continue
    return {}
