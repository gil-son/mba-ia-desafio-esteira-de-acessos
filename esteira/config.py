"""Configuração central da esteira: endereços, modelos e caminhos.

Lê variáveis do ambiente (carregadas do `.env` pelo python-dotenv). Nenhum
segredo é embutido aqui; o `.env.example` lista as variáveis esperadas.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Raiz do projeto (…/mba-ia-desafio-esteira-de-acessos).
RAIZ = Path(__file__).resolve().parent.parent

# Dados da empresa. Lemos apenas a política como DADO (regra de negócio em
# código); o diretório nunca é lido direto do arquivo — só pelo MCP.
CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"

# Pasta de estado persistente (banco de sessões e trilha). Fica em `var/`,
# que já está no .gitignore.
VAR = RAIZ / "var"

# Endereços dos serviços da Nimbus.
URL_SISTEMAS = os.environ.get("NIMBUS_SISTEMAS_URL", "http://localhost:8100")
URL_MCP = os.environ.get("NIMBUS_MCP_URL", "http://localhost:8765/mcp")

# Modelos Gemini. Um para extrair (desenvolvimento/execução) e, se quiser,
# outro para validar — a escolha fica a cargo de quem roda, via .env.
MODELO_EXTRATOR = os.environ.get("ESTEIRA_MODELO_EXTRATOR", "gemini-3.8-flash")

# Chave do Google AI Studio (usada pelo ADK/google-genai).
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY", "")

# Modo de teste sem LLM: quando ligado, o extrator usa regras determinísticas
# em vez de chamar o Gemini. Útil para validar o workflow ponta a ponta sem cota.
FAKE_LLM = os.environ.get("ESTEIRA_FAKE_LLM", "0") == "1"

# Política de retentativa para as escritas nos sistemas (Garantia 3).
MAX_TENTATIVAS = int(os.environ.get("ESTEIRA_MAX_TENTATIVAS", "8"))
BACKOFF_INICIAL_S = float(os.environ.get("ESTEIRA_BACKOFF_S", "0.3"))

# Domínio de e-mail corporativo.
DOMINIO_EMAIL = "nimbus.dev"


def db_url_sessoes() -> str:
    """URL SQLAlchemy async do banco de sessões do ADK (persistência/retomada)."""
    VAR.mkdir(parents=True, exist_ok=True)
    return f"sqlite+aiosqlite:///{VAR / 'esteira-sessoes.db'}"


def caminho_pedidos() -> Path:
    """Arquivo SQLite com o estado dos pedidos e a trilha de auditoria."""
    VAR.mkdir(parents=True, exist_ok=True)
    return VAR / "esteira-pedidos.db"
