"""
Integração com o OneDrive (Microsoft Graph) para a aba "Investimentos" do Mini App —
só leitura (fase 1): sincroniza periodicamente com uma planilha pessoal do admin.

Sem ONEDRIVE_CLIENT_ID/ONEDRIVE_CLIENT_SECRET/ONEDRIVE_FILE_PATH a feature fica desligada
(mesmo padrão de GEMINI_API_KEY/WEBAPP_URL em config.py). O consentimento OAuth é único:
depois de autorizar uma vez (via /oauth/onedrive/callback em webapp.py), o refresh_token
fica em onedrive_token.json (nunca committado) e a sincronização roda sozinha.
"""
import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import requests

from config import (
    ONEDRIVE_CLIENT_ID,
    ONEDRIVE_CLIENT_SECRET,
    ONEDRIVE_FILE_PATH,
    ONEDRIVE_TENANT,
    WEBAPP_URL,
)

logger = logging.getLogger(__name__)

TOKEN_FILE = Path(__file__).parent / "onedrive_token.json"
AUTH_URL = f"https://login.microsoftonline.com/{ONEDRIVE_TENANT}/oauth2/v2.0/authorize"
TOKEN_URL = f"https://login.microsoftonline.com/{ONEDRIVE_TENANT}/oauth2/v2.0/token"
GRAPH_URL = "https://graph.microsoft.com/v1.0"
SCOPES = "offline_access Files.Read"
REDIRECT_URI = f"{WEBAPP_URL}/oauth/onedrive/callback"

SYNC_INTERVALO_MIN = 15   # intervalo entre sincronizações automáticas
TIMEOUT_S = 20
ABAS = ("Dashboard", "Portfólio EUA", "Portfólio Brasil", "Cripto & NFT")


def configurado() -> bool:
    """App registration pronta no .env (não diz se já foi autorizado)."""
    return bool(ONEDRIVE_CLIENT_ID and ONEDRIVE_CLIENT_SECRET and ONEDRIVE_FILE_PATH)


def conectado() -> bool:
    """Já passou pelo consentimento OAuth (tem token salvo)."""
    return TOKEN_FILE.exists()


def url_autorizacao(state: str) -> str:
    params = {
        "client_id": ONEDRIVE_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "response_mode": "query",
        "scope": SCOPES,
        "state": state,
    }
    return f"{AUTH_URL}?{urlencode(params)}"


# ─── Token ─────────────────────────────────────────────────────────────────────

def _carregar_token():
    if not TOKEN_FILE.exists():
        return None
    try:
        return json.loads(TOKEN_FILE.read_text("utf-8"))
    except (ValueError, OSError):
        return None


def _salvar_token(dados: dict) -> None:
    dados = dict(dados)
    dados["obtido_em"] = time.time()
    TOKEN_FILE.write_text(json.dumps(dados), encoding="utf-8")


def trocar_codigo(code: str) -> None:
    """Troca o `code` do redirect OAuth pelo primeiro access_token/refresh_token."""
    resp = requests.post(TOKEN_URL, data={
        "client_id": ONEDRIVE_CLIENT_ID,
        "client_secret": ONEDRIVE_CLIENT_SECRET,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
    }, timeout=TIMEOUT_S)
    resp.raise_for_status()
    _salvar_token(resp.json())


def _renovar(refresh_token: str) -> dict:
    resp = requests.post(TOKEN_URL, data={
        "client_id": ONEDRIVE_CLIENT_ID,
        "client_secret": ONEDRIVE_CLIENT_SECRET,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "scope": SCOPES,
    }, timeout=TIMEOUT_S)
    resp.raise_for_status()
    dados = resp.json()
    _salvar_token(dados)
    return dados


def _access_token() -> str:
    dados = _carregar_token()
    if not dados:
        raise RuntimeError("OneDrive não conectado.")
    expira_em = dados.get("obtido_em", 0) + dados.get("expires_in", 0)
    if time.time() >= expira_em - 60:
        dados = _renovar(dados["refresh_token"])
    return dados["access_token"]


# ─── Leitura da planilha (Graph já devolve os valores calculados, sem fórmula) ─

def _ler_aba(aba: str) -> list:
    url = (f"{GRAPH_URL}/me/drive/root:{ONEDRIVE_FILE_PATH}:"
           f"/workbook/worksheets('{aba}')/usedRange(valuesOnly=true)")
    resp = requests.get(url, headers={"Authorization": f"Bearer {_access_token()}"}, timeout=TIMEOUT_S)
    resp.raise_for_status()
    return resp.json().get("values", [])


def _num(v, default: float = 0.0) -> float:
    return float(v) if isinstance(v, (int, float)) else default


def _tabela(linhas: list) -> list:
    """Acha o cabeçalho pela coluna 'Ativo' e lê as linhas seguintes até acabar ou bater 'TOTAL'."""
    cab_i = next((i for i, l in enumerate(linhas) if l and l[0] == "Ativo"), None)
    if cab_i is None:
        return []
    cab = linhas[cab_i]
    itens = []
    for linha in linhas[cab_i + 1:]:
        if not linha or not linha[0] or linha[0] == "TOTAL":
            break
        itens.append({cab[i]: linha[i] for i in range(min(len(cab), len(linha)))})
    return itens


def _ativos(linhas: list, col_total: str, col_pct: str) -> list:
    return [
        {
            "ativo": it.get("Ativo", ""),
            "tipo": it.get("Tipo", ""),
            "segmento": it.get("Segmento", ""),
            "total": _num(it.get(col_total)),
            "pct": _num(it.get(col_pct)),
        }
        for it in _tabela(linhas)
    ]


def _cripto(linhas: list) -> list:
    return [
        {
            "ativo": it.get("Ativo", ""),
            "nome": it.get("Nome", ""),
            "investido": _num(it.get("Invest. (R$)")),
            "atual": _num(it.get("Atual (R$)")),
            "lucro": _num(it.get("Lucro/Prej. (R$)")),
            "rentabilidade": _num(it.get("Rentabilidade")),
        }
        for it in _tabela(linhas)
    ]


def _dashboard(linhas: list) -> dict:
    """Números fixos do card-resumo (planilha não tem uma tabela aqui, só rótulo+valor espalhados)."""
    def cel(r, c):
        return linhas[r][c] if r < len(linhas) and c < len(linhas[r]) else None
    return {
        "total_geral": _num(cel(4, 0)),
        "carteira_eua": {"total": _num(cel(4, 2)), "descricao": cel(5, 2) or ""},
        "carteira_brasil": {"total": _num(cel(8, 0)), "descricao": cel(9, 0) or ""},
        "dividendos_eua": {"total": _num(cel(8, 2)), "descricao": cel(9, 2) or ""},
        "carteira_cripto": {"total": _num(cel(12, 0)), "descricao": cel(13, 0) or ""},
        "imposto_eua": {"total": _num(cel(12, 2)), "descricao": cel(13, 2) or ""},
    }


def _sincronizar() -> dict:
    valores = {aba: _ler_aba(aba) for aba in ABAS}
    dados = _dashboard(valores["Dashboard"])
    dados["portfolio_eua"] = _ativos(valores["Portfólio EUA"], "Total Invest. (US$)", "% Portfólio")
    dados["portfolio_brasil"] = _ativos(valores["Portfólio Brasil"], "Total Invest. (R$)", "% Portfólio")
    dados["cripto"] = _cripto(valores["Cripto & NFT"])
    dados["atualizado_em"] = datetime.now(timezone.utc).isoformat()
    return dados


async def sincronizar():
    """None se a feature não está pronta (não configurada/conectada) ou se algo falhou."""
    if not configurado() or not conectado():
        return None
    try:
        return await asyncio.get_running_loop().run_in_executor(None, _sincronizar)
    except Exception:
        logger.exception("Falha ao sincronizar investimentos com o OneDrive")
        return None


# ─── Ciclo em background (mesmo padrão de agenda.ciclo_diario) ────────────────

async def ciclo_sincronizacao(application) -> None:
    cache = application.bot_data.setdefault("investimentos_cache", {})
    await asyncio.sleep(30)
    while True:
        try:
            dados = await sincronizar()
            if dados is not None:
                cache.clear()
                cache.update(dados)
                logger.info("Investimentos sincronizados do OneDrive")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Falha no ciclo de sincronização do OneDrive")
        await asyncio.sleep(SYNC_INTERVALO_MIN * 60)


async def iniciar_sync_investimentos(application) -> None:
    application.bot_data.setdefault("investimentos_cache", {})
    application.bot_data["onedrive_task"] = asyncio.create_task(ciclo_sincronizacao(application))


async def parar_sync_investimentos(application) -> None:
    tarefa = application.bot_data.pop("onedrive_task", None)
    if tarefa is not None:
        tarefa.cancel()
        try:
            await tarefa
        except asyncio.CancelledError:
            pass
