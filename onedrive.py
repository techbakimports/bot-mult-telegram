"""
Integração com o OneDrive (Microsoft Graph) para a aba "Investimentos" do Mini App —
só leitura (fase 1): sincroniza periodicamente com uma planilha pessoal do admin.

Sem ONEDRIVE_CLIENT_ID/ONEDRIVE_CLIENT_SECRET/ONEDRIVE_FILE_PATH a feature fica desligada
(mesmo padrão de GEMINI_API_KEY/WEBAPP_URL em config.py). O consentimento OAuth é único:
depois de autorizar uma vez (via /oauth/onedrive/callback em webapp.py), o refresh_token
fica em onedrive_token.json (nunca committado) e a sincronização roda sozinha.
"""
import asyncio
import io
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

import requests
from openpyxl import load_workbook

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
TIMEOUT_EXCEL_S = 60      # a 1ª chamada ao Excel Online abre a pasta de trabalho e demora mais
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
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(dados, f)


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


# ─── Leitura da planilha ───────────────────────────────────────────────────────
# Caminho principal: API de workbook do Graph (Excel Online), que devolve os valores
# recalculados na hora — não depende de quem salvou o arquivo por último ter recalculado
# as fórmulas (uma edição feita fora do Excel deixa os valores gravados desatualizados).
# Se o Excel Online recusar o arquivo (ex.: 501 unsupportedWorkbook quando ele tem algum
# defeito), o arquivo é baixado e lido com openpyxl, usando os valores gravados nele.

def _ref(ref: str) -> tuple:
    """'B6' -> (6, 2)."""
    letras = ref.rstrip("0123456789")
    col = 0
    for ch in letras:
        col = col * 26 + ord(ch) - 64
    return int(ref[len(letras):]), col


class _Grade:
    """Valores de uma aba, a partir da célula de canto (linha0, col0). Vazio vira None."""

    def __init__(self, linhas, linha0: int = 1, col0: int = 1):
        self.linhas = [tuple(None if v == "" else v for v in linha) for linha in linhas]
        self.linha0, self.col0 = linha0, col0

    def valor(self, ref: str):
        linha, col = _ref(ref)
        i, j = linha - self.linha0, col - self.col0
        if 0 <= i < len(self.linhas) and 0 <= j < len(self.linhas[i]):
            return self.linhas[i][j]
        return None


def _ler_excel_online() -> dict:
    base = f"{GRAPH_URL}/me/drive/root:{ONEDRIVE_FILE_PATH}:/workbook/worksheets"
    headers = {"Authorization": f"Bearer {_access_token()}"}
    abas = {}
    for nome in ABAS:
        url = f"{base}('{quote(nome, safe='')}')/usedRange(valuesOnly=true)"
        resp = requests.get(url, headers=headers, timeout=TIMEOUT_EXCEL_S)
        resp.raise_for_status()
        corpo = resp.json()
        # address vem como "'Portfólio EUA'!B2:J17"; o canto superior esquerdo situa a grade
        linha0, col0 = _ref(corpo["address"].rsplit("!", 1)[-1].split(":")[0])
        abas[nome] = _Grade(corpo["values"], linha0, col0)
    return abas


def _ler_arquivo() -> dict:
    url = f"{GRAPH_URL}/me/drive/root:{ONEDRIVE_FILE_PATH}:/content"
    resp = requests.get(url, headers={"Authorization": f"Bearer {_access_token()}"}, timeout=TIMEOUT_S)
    resp.raise_for_status()
    wb = load_workbook(io.BytesIO(resp.content), data_only=True)
    # sem limites, iter_rows começa em A1
    return {nome: _Grade(wb[nome].iter_rows(values_only=True)) for nome in ABAS}


def _ler_planilha() -> dict:
    try:
        return _ler_excel_online()
    except Exception:
        logger.warning("Excel Online não leu a planilha; usando os valores gravados no arquivo", exc_info=True)
        return _ler_arquivo()


def _num(v, default: float = 0.0) -> float:
    return float(v) if isinstance(v, (int, float)) else default


def _tabela(grade: _Grade) -> list:
    """Acha o cabeçalho pela célula 'Ativo' e lê as linhas seguintes até acabar ou bater 'TOTAL'."""
    linhas = grade.linhas
    for i, linha in enumerate(linhas):
        if "Ativo" not in linha:
            continue
        c0 = linha.index("Ativo")
        cab = linha[c0:]
        itens = []
        for resto in linhas[i + 1:]:
            resto = resto[c0:]
            if not resto or not resto[0] or resto[0] == "TOTAL":
                break
            itens.append(dict(zip(cab, resto)))
        return itens
    return []


def _ativos(grade: _Grade, col_total: str, col_pct: str) -> list:
    return [
        {
            "ativo": it.get("Ativo", ""),
            "tipo": it.get("Tipo", ""),
            "segmento": it.get("Segmento", ""),
            "total": _num(it.get(col_total)),
            "pct": _num(it.get(col_pct)),
        }
        for it in _tabela(grade)
    ]


def _cripto(grade: _Grade) -> list:
    return [
        {
            "ativo": it.get("Ativo", ""),
            "nome": it.get("Nome", ""),
            "investido": _num(it.get("Invest. (R$)")),
            "atual": _num(it.get("Atual (R$)")),
            "lucro": _num(it.get("Lucro/Prej. (R$)")),
            "rentabilidade": _num(it.get("Rentabilidade")),
        }
        for it in _tabela(grade)
    ]


def _dashboard(grade: _Grade) -> dict:
    """Números fixos do card-resumo (planilha não tem uma tabela aqui, só rótulo+valor espalhados)."""
    def item(cel_valor, cel_desc):
        return {"total": _num(grade.valor(cel_valor)), "descricao": grade.valor(cel_desc) or ""}
    return {
        "total_geral": _num(grade.valor("B6")),
        "carteira_eua": item("D6", "D7"),
        "carteira_brasil": item("B10", "B11"),
        "dividendos_eua": item("D10", "D11"),
        "carteira_cripto": item("B14", "B15"),
        "imposto_eua": item("D14", "D15"),
    }


def _sincronizar() -> dict:
    abas = _ler_planilha()
    dados = _dashboard(abas["Dashboard"])
    dados["portfolio_eua"] = _ativos(abas["Portfólio EUA"], "Total Invest. (US$)", "% Portfólio")
    dados["portfolio_brasil"] = _ativos(abas["Portfólio Brasil"], "Total Invest. (R$)", "% Portfólio")
    dados["cripto"] = _cripto(abas["Cripto & NFT"])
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
