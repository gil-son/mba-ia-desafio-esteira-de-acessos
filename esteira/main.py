"""Sobe a API da esteira em http://localhost:8000.

    uv run esteira-api

Variáveis esperadas no `.env` (veja `.env.example`): GOOGLE_API_KEY, e
opcionalmente ESTEIRA_MODELO_EXTRATOR, NIMBUS_SISTEMAS_URL, NIMBUS_MCP_URL.
"""

from __future__ import annotations

import os

import uvicorn

HOST = "0.0.0.0"
PORTA = int(os.environ.get("ESTEIRA_PORTA", "8000"))


def main() -> None:
    print(f"Esteira de acessos da Nimbus em http://localhost:{PORTA}")
    uvicorn.run("esteira.api:app", host=HOST, port=PORTA)


if __name__ == "__main__":
    main()
