"""Requisito 1 — o agente que lê o pedido.

O extrator transforma o texto livre do RH em um pedido estruturado:
`{tipo, pessoa, time, cargo, nivel}`. Essa é a única parte em que o modelo
"lê" o pedido; ele NÃO decide acesso (isso é a política, em código) e a
conferência no diretório é feita depois, por código, via MCP.

Duas implementações atrás da mesma interface:
- `GeminiExtrator`: um `LlmAgent` do ADK com `output_schema` (conceito do curso),
  rodado por um `Runner`. É o extrator de produção.
- `ExtratorFake`: regras determinísticas, sem LLM. Serve para validar o workflow
  ponta a ponta sem gastar cota (ligado por `ESTEIRA_FAKE_LLM=1`).
"""

from __future__ import annotations

import re
from typing import Optional, Protocol

from pydantic import BaseModel

from esteira.config import FAKE_LLM, MODELO_EXTRATOR
from esteira.diretorio import Diretorio, normalizar


class PedidoExtraido(BaseModel):
    """Saída estruturada do extrator (output schema do agente)."""

    tipo: Optional[str] = None       # "admissao" | "desligamento"
    pessoa: Optional[str] = None     # nome completo
    time: Optional[str] = None       # texto/id do time, conferido depois no MCP
    cargo: Optional[str] = None      # texto/id do cargo
    nivel: Optional[str] = None      # junior | pleno | senior


class Extrator(Protocol):
    async def extrair(self, texto: str) -> PedidoExtraido: ...


INSTRUCAO = """Você lê um pedido do RH da Nimbus, escrito em português livre, e \
extrai um pedido estruturado. Devolva SOMENTE o JSON do schema.

Regras:
- `tipo`: "admissao" quando é uma entrada/contratação; "desligamento" quando é \
uma saída/demissão. Se não der para saber, deixe null.
- `pessoa`: o nome completo da pessoa citada.
- `time`, `cargo`, `nivel`: só na admissão. Use os identificadores canônicos abaixo. \
Se algum não aparecer no texto, deixe null (NÃO invente).

Times válidos (id): {times}
Cargos válidos (id): {cargos}
Níveis válidos: {niveis}

Mapeie flexões para o id canônico. Exemplos: "engenheira de software" -> \
"engenheiro-de-software"; "analista de produto" -> "analista-de-produto"; \
"plena" -> "pleno"; "sênior" -> "senior"; "júnior" -> "junior". Para o time, \
devolva o id (ex.: "time de Dados" -> "dados"); se o time citado não estiver na \
lista, devolva o nome como veio, que a conferência será feita depois.
"""


class GeminiExtrator:
    """Extrator de produção: LlmAgent com output_schema, rodado por um Runner."""

    def __init__(self, diretorio: Diretorio, modelo: str = MODELO_EXTRATOR) -> None:
        self._diretorio = diretorio
        self._modelo = modelo
        self._agente = None

    async def _instrucao(self) -> str:
        times = [t["id"] for t in await self._diretorio.listar_times()]
        cargos_dados = await self._diretorio.listar_cargos()
        cargos = [c["id"] for c in cargos_dados.get("cargos", [])]
        niveis = cargos_dados.get("niveis", [])
        return INSTRUCAO.format(times=", ".join(times), cargos=", ".join(cargos), niveis=", ".join(niveis))

    async def _construir(self):
        if self._agente is not None:
            return self._agente
        from google.adk.agents import LlmAgent

        self._agente = LlmAgent(
            name="extrator",
            model=self._modelo,
            instruction=await self._instrucao(),
            output_schema=PedidoExtraido,
            output_key="pedido_extraido",
            disallow_transfer_to_parent=True,
            disallow_transfer_to_peers=True,
        )
        return self._agente

    async def extrair(self, texto: str) -> PedidoExtraido:
        import uuid

        from google.adk.apps.app import App
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService
        from google.genai import types

        agente = await self._construir()
        runner = Runner(
            app=App(name="esteira-extrator", root_agent=agente),
            session_service=InMemorySessionService(),
        )
        sid = f"extr-{uuid.uuid4().hex[:8]}"
        await runner.session_service.create_session(
            app_name="esteira-extrator", user_id="rh", session_id=sid
        )
        msg = types.Content(role="user", parts=[types.Part(text=texto)])
        texto_final = ""
        async for ev in runner.run_async(user_id="rh", session_id=sid, new_message=msg):
            if ev.content and ev.content.parts:
                for parte in ev.content.parts:
                    if parte.text:
                        texto_final = parte.text
        sessao = await runner.session_service.get_session(
            app_name="esteira-extrator", user_id="rh", session_id=sid
        )
        # Com output_schema, a saída estruturada fica em state[output_key]; caímos
        # para o texto do evento final se por algum motivo o state vier vazio.
        bruto = (sessao.state or {}).get("pedido_extraido")
        if isinstance(bruto, dict):
            return PedidoExtraido(**bruto)
        if isinstance(bruto, str) and bruto.strip():
            return PedidoExtraido.model_validate_json(bruto)
        if texto_final.strip():
            try:
                return PedidoExtraido.model_validate_json(texto_final)
            except ValueError:
                pass
        return PedidoExtraido()


class ExtratorFake:
    """Extrator determinístico, sem LLM — só para validação local do workflow."""

    def __init__(self, diretorio: Diretorio) -> None:
        self._diretorio = diretorio

    async def extrair(self, texto: str) -> PedidoExtraido:
        alvo = normalizar(texto)
        tipo = None
        if "admiss" in alvo:
            tipo = "admissao"
        elif "deslig" in alvo:
            tipo = "desligamento"

        pessoa = _extrair_nome(texto)
        time = await _resolver_time_no_texto(self._diretorio, texto)
        cargo = await self._diretorio.resolver_cargo(texto)
        nivel = await self._diretorio.resolver_nivel(texto)
        return PedidoExtraido(tipo=tipo, pessoa=pessoa, time=time, cargo=cargo, nivel=nivel)


def _extrair_nome(texto: str) -> Optional[str]:
    # Nome próprio logo após o verbo (admissão/desligamento de/do/da ...).
    m = re.search(
        r"(?:admiss\w+|deslig\w+)\s+(?:d[oae]s?\s+)?"
        r"([A-ZÀ-Ý][\wÀ-ÿ]+(?:\s+[A-ZÀ-Ý][\wÀ-ÿ]+)+)",
        texto,
    )
    if m:
        return m.group(1).strip(" ,.")
    # Fallback: primeira sequência de duas palavras capitalizadas.
    m = re.search(r"([A-ZÀ-Ý][\wÀ-ÿ]+\s+[A-ZÀ-Ý][\wÀ-ÿ]+)", texto)
    return m.group(1).strip(" ,.") if m else None


async def _resolver_time_no_texto(diretorio: Diretorio, texto: str) -> Optional[str]:
    alvo = normalizar(texto)
    for t in await diretorio.listar_times():
        if normalizar(t["id"]) in alvo or normalizar(t["nome"]) in alvo:
            return t["id"]
    # Pode ser um time inexistente citado (ex.: "Jurídico"); devolve a palavra
    # após "time" para a conferência no MCP recusar depois.
    m = re.search(r"time\s+(?:de\s+|d[oa]\s+)?([A-Za-zÀ-ÿ]+)", texto, re.IGNORECASE)
    return m.group(1) if m else None


def criar_extrator(diretorio: Diretorio) -> Extrator:
    """Fábrica: escolhe o extrator conforme a configuração."""
    return ExtratorFake(diretorio) if FAKE_LLM else GeminiExtrator(diretorio)
