"""
Mini App do Telegram — dashboard da carteira.

Servidor aiohttp que roda DENTRO do processo do bot (sem serviço extra) e escuta só em
127.0.0.1; o Caddy publica o HTTPS na frente. Os gráficos são desenhados no celular, o
servidor só devolve JSON com os números da carteira (somente leitura).

Segurança: toda chamada à API precisa do `initData` assinado pelo Telegram (HMAC com o
token do bot). O ID do usuário vem SEMPRE desse dado validado — nunca da URL — e só o
AUTHORIZED_ID tem acesso.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web

import wallet
from config import AUTHORIZED_ID, TOKEN, WEBAPP_HOST, WEBAPP_PORT, WEBAPP_URL

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "webapp"
INIT_DATA_MAX_AGE = 3600  # segundos; initData mais velho que isso é recusado

# Só estes arquivos são servidos (nada de listar diretório ou ler caminho arbitrário)
_ARQUIVOS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}

_CSP = (
    "default-src 'none'; "
    "script-src 'self' https://telegram.org; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "frame-ancestors https://*.telegram.org https://telegram.org"
)

_HEADERS_SEGURANCA = {
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def validate_init_data(init_data: str, token: str, max_age: int = INIT_DATA_MAX_AGE, now: float = None):
    """Valida o `initData` do Telegram WebApp e devolve o dict do usuário, ou None se inválido.

    Algoritmo oficial: secret = HMAC_SHA256(key="WebAppData", msg=token);
    hash = HMAC_SHA256(key=secret, msg=campos ordenados "k=v" separados por \\n, sem o hash).
    """
    if not init_data or not token:
        return None
    try:
        campos = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None

    recebido = campos.pop("hash", None)
    if not recebido:
        return None

    data_check = "\n".join(f"{k}={campos[k]}" for k in sorted(campos))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    esperado = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(esperado, recebido):
        return None

    try:
        auth_date = int(campos.get("auth_date", "0"))
    except ValueError:
        return None
    agora = time.time() if now is None else now
    if auth_date <= 0 or agora - auth_date > max_age or auth_date - agora > 300:
        return None

    try:
        user = json.loads(campos.get("user", ""))
    except (ValueError, TypeError):
        return None
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        return None
    return user


def _autenticar_telegram(request: web.Request):
    """Autenticação de produção: initData assinado + usuário autorizado."""
    user = validate_init_data(request.headers.get("X-Telegram-Init-Data", ""), TOKEN)
    if user is None or user["id"] != AUTHORIZED_ID:
        return None
    return user


def _json(dados: dict, status: int = 200) -> web.Response:
    return web.json_response(dados, status=status, headers=_HEADERS_SEGURANCA)


def build_app(authenticate=_autenticar_telegram) -> web.Application:
    """Monta a aplicação. `authenticate(request)` devolve o dict do usuário ou None."""

    async def servir_arquivo(request: web.Request) -> web.Response:
        nome, tipo = _ARQUIVOS[request.path]
        corpo = await asyncio.get_running_loop().run_in_executor(
            None, (WEB_DIR / nome).read_bytes
        )
        return web.Response(body=corpo, headers={**_HEADERS_SEGURANCA, "Content-Type": tipo})

    async def dashboard(request: web.Request) -> web.Response:
        user = authenticate(request)
        if user is None:
            return _json({"erro": "nao_autorizado"}, 401)

        agora = datetime.now()
        try:
            mes = int(request.query.get("mes", agora.month))
            ano = int(request.query.get("ano", agora.year))
        except ValueError:
            return _json({"erro": "parametros_invalidos"}, 400)
        if not (1 <= mes <= 12 and 2000 <= ano <= 2100):
            return _json({"erro": "parametros_invalidos"}, 400)

        # SQLite é síncrono: roda fora do event loop para não travar o bot
        dados = await asyncio.get_running_loop().run_in_executor(
            None, wallet.dashboard_data, user["id"], mes, ano
        )
        return _json(dados)

    app = web.Application()
    for caminho in _ARQUIVOS:
        app.router.add_get(caminho, servir_arquivo)
    app.router.add_get("/api/dashboard", dashboard)
    return app


# ─── Integração com o ciclo de vida do bot (post_init / post_shutdown) ────────

async def start_webapp(application) -> None:
    """Sobe o servidor do Mini App junto com o bot. Falha aqui nunca derruba o bot."""
    if not WEBAPP_URL:
        return
    try:
        runner = web.AppRunner(build_app(), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, WEBAPP_HOST, WEBAPP_PORT).start()
        application.bot_data["webapp_runner"] = runner
        print(f"✅ Mini App em http://{WEBAPP_HOST}:{WEBAPP_PORT} (público: {WEBAPP_URL})")
    except Exception:
        logger.exception("Não foi possível iniciar o Mini App (o bot segue funcionando)")


async def stop_webapp(application) -> None:
    runner = application.bot_data.pop("webapp_runner", None)
    if runner is not None:
        await runner.cleanup()
