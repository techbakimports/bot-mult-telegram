"""
Mini App do Telegram — carteira de gastos, lista de compras e controle de acesso.

Servidor aiohttp que roda DENTRO do processo do bot (sem serviço extra) e escuta só em
127.0.0.1; o Caddy publica o HTTPS na frente. A tela roda no celular; o servidor só valida
a identidade, aplica as regras e acessa o SQLite de cada usuário.

Identidade e segurança:
- Toda chamada à API leva o `initData` assinado pelo Telegram (HMAC com o token do bot).
- O ID do usuário vem SEMPRE desse dado validado — nunca de URL ou corpo da requisição —
  e cada usuário só enxerga o próprio banco (`gastos/<user_id>.db`).
- Quem pode entrar é decidido por `acesso.py` (administrador + usuários liberados por ele).
"""
import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, WebAppInfo
from telegram.error import BadRequest

import acesso
import agenda
import historico
import invest
import lancamentos
import leitor
import onedrive
import relatorio
import wallet
from config import CARTEIRA_BOT_TOKEN, WEBAPP_HOST, WEBAPP_PORT, WEBAPP_URL

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "webapp"
INIT_DATA_MAX_AGE = 3600  # segundos; initData mais velho que isso é recusado
CORPO_MAX_BYTES = 16 * 1024
HISTORICO_TTL_S = 120  # quanto tempo o histórico de investimentos lido da planilha vale
SUPORTE_POR_HORA = 3   # mensagens de suporte por pessoa
SUPORTE_MIN, SUPORTE_MAX = 5, 500   # tamanho da mensagem, em caracteres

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
    "img-src 'self' data: blob:; "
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


# ─── Validação do initData ────────────────────────────────────────────────────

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
    if not isinstance(user, dict) or not acesso.id_valido(user.get("id")):
        return None
    return user


def _autenticar_telegram(request: web.Request):
    """Autenticação de produção: só initData assinado. (Quem pode entrar é decidido depois.)"""
    return validate_init_data(request.headers.get("X-Telegram-Init-Data", ""), CARTEIRA_BOT_TOKEN)


# ─── Sessão liberada por PIN ──────────────────────────────────────────────────
# Depois de acertar o PIN o servidor entrega um token assinado (HMAC) que vale poucos minutos
# e é renovado a cada chamada (janela deslizante). O segredo nasce a cada início do bot,
# então reiniciar o bot exige digitar o PIN de novo. O token fica só na memória da página.

SEGREDO_SESSAO = secrets.token_bytes(32)
SESSAO_TTL = 20 * 60  # segundos sem usar até pedir o PIN de novo


def _assinar_sessao(base: str) -> str:
    return hmac.new(SEGREDO_SESSAO, base.encode(), hashlib.sha256).hexdigest()


def emitir_sessao(user_id: int, agora: float = None) -> str:
    exp = int((time.time() if agora is None else agora) + SESSAO_TTL)
    base = f"{user_id}.{exp}"
    return f"{base}.{_assinar_sessao(base)}"


def sessao_valida(token: str, user_id: int, agora: float = None) -> bool:
    partes = (token or "").split(".")
    if len(partes) != 3 or not (partes[0].isdigit() and partes[1].isdigit()):
        return False
    base = f"{partes[0]}.{partes[1]}"
    if not hmac.compare_digest(_assinar_sessao(base), partes[2]):
        return False
    agora = time.time() if agora is None else agora
    return int(partes[0]) == user_id and agora < int(partes[1]) <= agora + SESSAO_TTL + 5


# ─── Utilidades de resposta ───────────────────────────────────────────────────

def _json(dados: dict, status: int = 200) -> web.Response:
    return web.json_response(dados, status=status, headers=_HEADERS_SEGURANCA)


def _erro(codigo: str, mensagem: str, status: int) -> web.Response:
    return _json({"erro": codigo, "mensagem": mensagem}, status)


_tarefas = set()  # referências fortes: evita que tarefas em segundo plano sejam coletadas no meio


def _disparar(coro) -> None:
    tarefa = asyncio.ensure_future(coro)
    _tarefas.add(tarefa)
    tarefa.add_done_callback(_tarefas.discard)


class _Requisicao(Exception):
    """Requisição malformada (corpo/parâmetros)."""


async def _bg(fn, *args):
    """SQLite é síncrono: roda fora do event loop para não travar o bot."""
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


async def _corpo(request: web.Request) -> dict:
    """Lê o corpo JSON (até CORPO_MAX_BYTES). O limite do servidor é maior só por causa da foto."""
    if request.content_length is not None and request.content_length > CORPO_MAX_BYTES:
        raise web.HTTPRequestEntityTooLarge(max_size=CORPO_MAX_BYTES, actual_size=request.content_length)
    bruto = await request.read()
    if len(bruto) > CORPO_MAX_BYTES:   # corpo em partes (sem Content-Length)
        raise web.HTTPRequestEntityTooLarge(max_size=CORPO_MAX_BYTES, actual_size=len(bruto))
    try:
        dados = json.loads(bruto)
    except (ValueError, UnicodeDecodeError):
        raise _Requisicao("JSON inválido.")
    if not isinstance(dados, dict):
        raise _Requisicao("Corpo inválido.")
    return dados


def _id_da_url(request: web.Request, nome: str = "id") -> int:
    try:
        return int(request.match_info[nome])
    except (KeyError, ValueError):
        raise _Requisicao("Identificador inválido.")


def _nome_exibicao(user: dict) -> str:
    nome = f"{user.get('first_name', '')} {user.get('last_name', '')}".strip()
    return acesso.limpar_nome(nome or user.get("username") or "")


def _rota(exige: str):
    """Decorador: autentica, confere o nível de acesso e a liberação por PIN.

    exige: 'validado' (qualquer conta Telegram válida), 'acesso' (admin/ativo) ou 'admin'.
    O handler recebe (request, user, status_acesso, pin) com pin = {"definido", "liberado"}:
    quem tem PIN só fica "liberado" com um token de sessão válido; o administrador sem PIN
    ainda não está liberado (precisa criar um). Usuário comum sem PIN é liberado direto.
    """
    def deco(fn):
        async def wrapper(request: web.Request) -> web.Response:
            user = request.app["authenticate"](request)
            if user is None:
                return _erro("nao_autorizado", "Abra o Mini App pelo botão dentro do Telegram.", 401)
            st = await _bg(acesso.status, user["id"])
            if exige == "acesso" and st not in ("admin", "ativo"):
                return _erro("sem_acesso", "Você não tem acesso à carteira.", 403)
            if exige == "admin" and st != "admin":
                return _erro("sem_acesso", "Apenas o administrador pode fazer isso.", 403)

            definido = await _bg(acesso.tem_pin, user["id"]) if st in ("admin", "ativo") else False
            sessao_ok = sessao_valida(request.headers.get("X-Sessao", ""), user["id"])
            liberado = sessao_ok if definido else (st == "ativo")
            if exige in ("acesso", "admin") and not liberado:
                return _erro("pin_necessario", "Digite seu PIN para continuar.", 403)

            try:
                resp = await fn(request, user, st, {"definido": definido, "liberado": liberado})
            except wallet.ErroValidacao as e:
                return _erro("invalido", str(e), 400)
            except _Requisicao as e:
                return _erro("requisicao_invalida", str(e), 400)
            except leitor.ErroLeitura as e:
                return _erro("leitura", str(e), 422)
            if definido and liberado and "X-Sessao" not in resp.headers:
                resp.headers["X-Sessao"] = emitir_sessao(user["id"])  # renova a janela
            return resp
        return wrapper
    return deco


# ─── Mensagens pelo bot (convite ao admin / aviso de liberação) ───────────────

def _teclado_abrir() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("💰 Abrir Carteira", web_app=WebAppInfo(url=WEBAPP_URL))]])


async def notificar_pedido(bot, user_id: int, nome: str) -> None:
    """Avisa o administrador, com botões para aprovar ou recusar. Nunca levanta exceção."""
    if bot is None:
        return
    try:
        teclado = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Aprovar", callback_data=f"acesso_ok_{user_id}"),
            InlineKeyboardButton("🚫 Recusar", callback_data=f"acesso_no_{user_id}"),
        ]])
        await bot.send_message(
            acesso.ADMIN_ID,
            f"👤 {nome or 'Alguém'} (ID {user_id}) pediu acesso à Carteira.",
            reply_markup=teclado,
        )
    except Exception:
        logger.exception("Não foi possível avisar o administrador sobre o pedido de acesso")


async def notificar_cadastro(bot, user_id: int, nome: str) -> None:
    """Avisa o administrador de uma nova carteira (cadastro livre), com botão para bloquear."""
    if bot is None:
        return
    try:
        teclado = InlineKeyboardMarkup([[InlineKeyboardButton("🚫 Bloquear", callback_data=f"acesso_no_{user_id}")]])
        await bot.send_message(
            acesso.ADMIN_ID, f"🆕 {nome or 'Alguém'} (ID {user_id}) criou uma carteira.", reply_markup=teclado
        )
    except Exception:
        logger.exception("Não foi possível avisar o administrador sobre o novo cadastro")


async def notificar_liberado(bot, user_id: int) -> None:
    """Avisa o usuário que foi liberado (só funciona se ele já conversou com o bot)."""
    if bot is None or not WEBAPP_URL:
        return
    try:
        await bot.send_message(user_id, "✅ Seu acesso à Carteira foi liberado!", reply_markup=_teclado_abrir())
    except Exception:
        logger.info("Não foi possível avisar o usuário %s da liberação (talvez nunca iniciou o bot)", user_id)


async def notificar_suporte(bot, user_id: int, nome: str, texto: str) -> bool:
    """Leva a mensagem de suporte ao administrador, com um botão para abrir a conversa com a pessoa.

    Devolve False se não conseguiu entregar (a tela avisa a pessoa, em vez de dizer "enviado").
    Texto puro: o conteúdo é digitado por outra pessoa, então nada de formatação do Telegram.
    """
    if bot is None:
        return False
    cabecalho = f"💬 Suporte — {nome or 'Alguém'} (ID {user_id})\n\n{texto}"
    try:
        try:
            teclado = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Abrir conversa", url=f"tg://user?id={user_id}")]])
            await bot.send_message(acesso.ADMIN_ID, cabecalho, reply_markup=teclado)
        except BadRequest:   # alguns perfis (privacidade) não aceitam o link: manda sem o botão
            await bot.send_message(acesso.ADMIN_ID, cabecalho)
        return True
    except Exception:
        logger.exception("Não foi possível entregar a mensagem de suporte ao administrador")
        return False


# ─── Investimentos / OneDrive (admin) ──────────────────────────────────────────
# Estado OAuth é só de setup (um admin, uma vez): guardar em memória do processo basta.

_oauth_states: dict = {}       # state -> expira_em (CSRF de uso único)
_OAUTH_STATE_TTL = 10 * 60


def _gerar_state() -> str:
    agora = time.time()
    for s, exp in list(_oauth_states.items()):
        if exp < agora:
            _oauth_states.pop(s, None)
    estado = secrets.token_urlsafe(24)
    _oauth_states[estado] = agora + _OAUTH_STATE_TTL
    return estado


def _pagina_oauth(mensagem: str) -> web.Response:
    corpo = f"<!doctype html><meta charset=utf-8><title>Carteira</title><body>{mensagem}</body>"
    return web.Response(text=corpo, content_type="text/html", headers=_HEADERS_SEGURANCA)


async def onedrive_callback(request: web.Request) -> web.Response:
    """Redirect da Microsoft depois do login — sem initData, autenticado só pelo `state`."""
    estado = request.query.get("state", "")
    valido = _oauth_states.pop(estado, None)
    if not estado or valido is None or valido < time.time():
        return _pagina_oauth("⚠️ Link expirado ou inválido. Volte ao Mini App e toque em Conectar de novo.")
    erro = request.query.get("error")
    if erro:
        return _pagina_oauth(f"⚠️ A Microsoft recusou a conexão ({erro}). Tente de novo.")
    code = request.query.get("code", "")
    if not code:
        return _pagina_oauth("⚠️ Resposta inválida da Microsoft.")
    try:
        await _bg(onedrive.trocar_codigo, code)
    except Exception:
        logger.exception("Falha ao trocar o code do OneDrive por token")
        return _pagina_oauth("⚠️ Não consegui concluir a conexão. Tente de novo.")
    return _pagina_oauth("✅ Conectado! Pode fechar essa aba e voltar pro Mini App.")


# ─── Aplicação ────────────────────────────────────────────────────────────────

def build_app(authenticate=_autenticar_telegram, bot=None, investimentos=None) -> web.Application:
    """Monta a aplicação. `authenticate(request)` devolve o dict do usuário Telegram ou None."""

    async def servir_arquivo(request: web.Request) -> web.Response:
        nome, tipo = _ARQUIVOS[request.path]
        corpo = await _bg((WEB_DIR / nome).read_bytes)
        return web.Response(body=corpo, headers={**_HEADERS_SEGURANCA, "Content-Type": tipo})

    # ── Sessão / login ──────────────────────────────────────────────────────

    @_rota("validado")
    async def me(request, user, st, pin):
        resposta = {
            "status": st,
            "id": user["id"],
            "nome": _nome_exibicao(user),
            "admin": st == "admin",
            "pin_definido": pin["definido"],
        }
        if st in ("admin", "ativo"):
            if pin["liberado"]:
                resposta["categorias"] = [{"chave": k, "rotulo": v} for k, v in wallet.CATEGORIAS.items()]
                resposta["saldo"] = await _bg(wallet.saldo_obter, user["id"])
            elif pin["definido"]:
                resposta["bloqueado"] = True   # precisa digitar o PIN
            else:
                resposta["criar_pin"] = True   # administrador ainda sem PIN: precisa criar
        else:
            resposta["cadastro_aberto"] = await _bg(acesso.cadastro_aberto)
        return _json(resposta)

    # ── PIN ─────────────────────────────────────────────────────────────────

    def _exigir_membro(st):
        if st not in ("admin", "ativo"):
            raise _Requisicao("Você não tem acesso à carteira.")

    def _tentativa(resultado, restante):
        """Converte o resultado de verificar_pin em erro HTTP (ou None se acertou)."""
        if resultado == "ok":
            return None
        if resultado == "bloqueado":
            minutos = max(1, (restante + 59) // 60)
            return _erro("pin_bloqueado", f"Muitas tentativas. Tente de novo em {minutos} min.", 429)
        if resultado == "errado":
            return _erro("pin_incorreto", f"PIN incorreto. Restam {restante} tentativa(s).", 401)
        return _erro("pin_necessario", "PIN não definido.", 400)

    @_rota("validado")
    async def pin_definir(request, user, st, pin):
        _exigir_membro(st)
        if pin["definido"]:
            raise _Requisicao("Você já tem um PIN. Use a opção de alterar.")
        d = await _corpo(request)
        if not acesso.pin_valido(d.get("pin")):
            raise wallet.ErroValidacao("O PIN deve ter de 4 a 8 números.")
        await _bg(acesso.definir_pin, user["id"], d["pin"])
        return _json({"sessao": emitir_sessao(user["id"])}, 201)

    @_rota("validado")
    async def pin_verificar(request, user, st, pin):
        _exigir_membro(st)
        d = await _corpo(request)
        resultado, restante = await _bg(acesso.verificar_pin, user["id"], d.get("pin"))
        erro = _tentativa(resultado, restante)
        if erro is not None:
            return erro
        return _json({"sessao": emitir_sessao(user["id"])})

    @_rota("validado")
    async def pin_alterar(request, user, st, pin):
        _exigir_membro(st)
        d = await _corpo(request)
        if not pin["definido"]:
            raise _Requisicao("Você ainda não tem PIN.")
        if not acesso.pin_valido(d.get("novo")):
            raise wallet.ErroValidacao("O novo PIN deve ter de 4 a 8 números.")
        resultado, restante = await _bg(acesso.verificar_pin, user["id"], d.get("atual"))
        erro = _tentativa(resultado, restante)
        if erro is not None:
            return erro
        await _bg(acesso.definir_pin, user["id"], d["novo"])
        return _json({"sessao": emitir_sessao(user["id"])})

    @_rota("validado")
    async def pin_remover(request, user, st, pin):
        _exigir_membro(st)
        if st == "admin":
            raise _Requisicao("O administrador não pode remover o PIN.")
        d = await _corpo(request)
        resultado, restante = await _bg(acesso.verificar_pin, user["id"], d.get("atual"))
        erro = _tentativa(resultado, restante)
        if erro is not None:
            return erro
        await _bg(acesso.remover_pin, user["id"])
        return _json({"ok": True})

    @_rota("validado")
    async def pedir_acesso(request, user, st, pin):
        nome = _nome_exibicao(user)
        if await _bg(acesso.cadastro_aberto):
            # Cadastro livre: a carteira é criada na hora (com tetos de usuários e de cadastros/hora)
            resultado = await _bg(acesso.cadastrar, user["id"], nome)
            if resultado == "criado":
                _disparar(notificar_cadastro(request.app["bot"], user["id"], nome))
        else:
            resultado = await _bg(acesso.pedir_acesso, user["id"], nome)
            if resultado == "criado":
                _disparar(notificar_pedido(request.app["bot"], user["id"], nome))
        return _json({"resultado": resultado, "status": await _bg(acesso.status, user["id"])})

    # ── Carteira ────────────────────────────────────────────────────────────

    @_rota("acesso")
    async def dashboard(request, user, st, pin):
        agora = datetime.now()
        try:
            mes = int(request.query.get("mes", agora.month))
            ano = int(request.query.get("ano", agora.year))
        except ValueError:
            raise _Requisicao("Parâmetros inválidos.")
        if not (1 <= mes <= 12 and 2000 <= ano <= 2100):
            raise _Requisicao("Parâmetros inválidos.")
        return _json(await _bg(wallet.dashboard_data, user["id"], mes, ano))

    @_rota("acesso")
    async def previsao(request, user, st, pin):
        return _json(await _bg(agenda.previsao_mes_seguinte, user["id"]))

    @_rota("acesso")
    async def relatorio_pdf(request, user, st, pin):
        agora = datetime.now()
        try:
            mes = int(request.query.get("mes", agora.month))
            ano = int(request.query.get("ano", agora.year))
        except ValueError:
            raise _Requisicao("Parâmetros inválidos.")
        if not (1 <= mes <= 12 and 2000 <= ano <= 2100):
            raise _Requisicao("Parâmetros inválidos.")
        pdf = await _bg(relatorio.gerar_pdf, user["id"], mes, ano)
        nome = f"carteira-{mes:02d}-{ano}.pdf"
        return web.Response(body=pdf, headers={
            **_HEADERS_SEGURANCA, "Content-Type": "application/pdf",
            "Content-Disposition": f"attachment; filename={nome}",
        })

    @_rota("acesso")
    async def lancar(request, user, st, pin):
        d = await _corpo(request)
        return _json(await _bg(
            wallet.lancar_gasto, user["id"], d.get("categoria"), d.get("valor"),
            d.get("descricao", ""), d.get("data"),
        ), 201)

    @_rota("acesso")
    async def excluir_gasto(request, user, st, pin):
        return _json(await _bg(wallet.excluir_gasto, user["id"], _id_da_url(request)))

    @_rota("acesso")
    async def saldo_adicionar(request, user, st, pin):
        d = await _corpo(request)
        return _json(await _bg(wallet.adicionar_saldo, user["id"], d.get("valor")))

    @_rota("acesso")
    async def saldo_zerar(request, user, st, pin):
        d = await _corpo(request)
        if d.get("confirmar") is not True:
            raise _Requisicao("Confirmação obrigatória.")
        return _json(await _bg(wallet.zerar_saldo, user["id"]))

    # ── Lista de compras ────────────────────────────────────────────────────

    @_rota("acesso")
    async def lista_obter(request, user, st, pin):
        return _json(await _bg(wallet.lista_obter, user["id"]))

    @_rota("acesso")
    async def lista_adicionar(request, user, st, pin):
        d = await _corpo(request)
        return _json(await _bg(
            wallet.lista_adicionar, user["id"], d.get("nome"), d.get("valor_unit"), d.get("quantidade", 1)
        ), 201)

    @_rota("acesso")
    async def lista_adicionar_lote(request, user, st, pin):
        d = await _corpo(request)
        itens = d.get("itens")
        if not isinstance(itens, list):
            raise _Requisicao("Lista de itens inválida.")
        return _json(await _bg(wallet.lista_adicionar_lote, user["id"], itens), 201)

    @_rota("acesso")
    async def lista_remover(request, user, st, pin):
        return _json(await _bg(wallet.lista_remover, user["id"], _id_da_url(request)))

    @_rota("acesso")
    async def lista_foto(request, user, st, pin):
        """Lê a etiqueta de uma foto (corpo = bytes da imagem). Devolve nome e valor SÓ para conferência."""
        if request.content_type not in ("image/jpeg", "image/png", "image/webp"):
            raise _Requisicao("Envie a foto como JPEG, PNG ou WEBP.")
        return _json(await leitor.ler_etiqueta_async(user["id"], await request.read()))

    @_rota("acesso")
    async def lista_foto_recibo(request, user, st, pin):
        """Lê um cupom fiscal inteiro (corpo = bytes da imagem). Devolve a lista de itens SÓ para conferência."""
        if request.content_type not in ("image/jpeg", "image/png", "image/webp"):
            raise _Requisicao("Envie a foto como JPEG, PNG ou WEBP.")
        return _json(await leitor.ler_recibo_async(user["id"], await request.read()))

    @_rota("acesso")
    async def lista_limpar(request, user, st, pin):
        return _json(await _bg(wallet.lista_limpar, user["id"]))

    @_rota("acesso")
    async def lista_finalizar(request, user, st, pin):
        d = await _corpo(request)
        return _json(await _bg(
            wallet.lista_finalizar, user["id"], d.get("categoria"), d.get("abater"), d.get("salvar")
        ))

    # ── Agenda: a receber ───────────────────────────────────────────────────

    @_rota("acesso")
    async def receber_listar(request, user, st, pin):
        return _json(await _bg(agenda.listar_dividas, user["id"]))

    @_rota("acesso")
    async def receber_criar(request, user, st, pin):
        d = await _corpo(request)
        return _json(await _bg(
            agenda.criar_divida, user["id"], d.get("pessoa"), d.get("descricao", ""), d.get("valor_parcela"),
            d.get("parcelas", 1), d.get("primeiro_vencimento"),
        ), 201)

    @_rota("acesso")
    async def parcela_receber(request, user, st, pin):
        d = await _corpo(request)
        somar = d.get("somar_saldo", False)   # a pessoa escolhe a cada recebimento (deve ser true/false)
        await _bg(agenda.receber_parcela, user["id"], _id_da_url(request), None, somar)
        return _json(await _bg(agenda.listar_dividas, user["id"]))

    @_rota("acesso")
    async def parcela_desfazer(request, user, st, pin):
        return _json(await _bg(agenda.desfazer_parcela, user["id"], _id_da_url(request)))

    @_rota("acesso")
    async def divida_excluir(request, user, st, pin):
        return _json(await _bg(agenda.excluir_divida, user["id"], _id_da_url(request)))

    # ── Agenda: contas fixas ────────────────────────────────────────────────

    @_rota("acesso")
    async def fixas_listar(request, user, st, pin):
        return _json(await _bg(agenda.listar_fixas, user["id"]))

    @_rota("acesso")
    async def fixas_criar(request, user, st, pin):
        d = await _corpo(request)
        return _json(await _bg(
            agenda.criar_fixa, user["id"], d.get("descricao"), d.get("categoria"), d.get("valor"), d.get("dia")
        ), 201)

    @_rota("acesso")
    async def fixa_pausar(request, user, st, pin):
        return _json(await _bg(agenda.alternar_fixa, user["id"], _id_da_url(request), False))

    @_rota("acesso")
    async def fixa_retomar(request, user, st, pin):
        return _json(await _bg(agenda.alternar_fixa, user["id"], _id_da_url(request), True))

    @_rota("acesso")
    async def fixa_excluir(request, user, st, pin):
        return _json(await _bg(agenda.excluir_fixa, user["id"], _id_da_url(request)))

    # ── Administração de usuários ───────────────────────────────────────────

    async def _painel() -> dict:
        return {
            "usuarios": await _bg(acesso.listar),
            "cadastro_aberto": await _bg(acesso.cadastro_aberto),
            "limite_usuarios": acesso.MAX_USUARIOS,
        }

    @_rota("admin")
    async def usuarios_listar(request, user, st, pin):
        return _json(await _painel())

    @_rota("admin")
    async def cadastro_alternar(request, user, st, pin):
        d = await _corpo(request)
        if not isinstance(d.get("aberto"), bool):
            raise _Requisicao("Valor inválido.")
        await _bg(acesso.definir_cadastro, d["aberto"])
        return _json(await _painel())

    @_rota("admin")
    async def usuarios_adicionar(request, user, st, pin):
        d = await _corpo(request)
        uid = d.get("id")
        if not acesso.id_valido(uid) or uid == acesso.ADMIN_ID:
            raise _Requisicao("ID de usuário inválido.")
        await _bg(acesso.definir, uid, "ativo", d.get("nome"))
        _disparar(notificar_liberado(request.app["bot"], uid))
        return _json(await _painel(), 201)

    @_rota("admin")
    async def usuarios_acao(request, user, st, pin):
        uid, acao = _id_da_url(request), request.match_info["acao"]
        if not acesso.id_valido(uid) or uid == acesso.ADMIN_ID:
            raise _Requisicao("ID de usuário inválido.")
        if acao == "aprovar":
            await _bg(acesso.definir, uid, "ativo")
            _disparar(notificar_liberado(request.app["bot"], uid))
        elif acao == "recusar":
            await _bg(acesso.definir, uid, "negado")
        elif acao == "remover":
            await _bg(acesso.remover, uid)
        elif acao == "resetpin":
            await _bg(acesso.remover_pin, uid)
        else:
            raise _Requisicao("Ação inválida.")
        return _json(await _painel())

    # ── Investimentos (admin) ───────────────────────────────────────────────

    async def _investimentos_corpo(request) -> dict:
        """O cache da planilha + o último lançamento feito por aqui (o que o botão Desfazer desfaz)."""
        return {**request.app["investimentos"], "ultimo_lancamento": await _bg(lancamentos.ultimo)}

    def _guardar_investimentos(request, dados: dict) -> None:
        cache = request.app["investimentos"]
        cache.clear()
        cache.update(dados)
        _invalidar_historico(request)   # gravou ou sincronizou: o histórico lido ficou velho

    def _invalidar_historico(request) -> None:
        cache = request.app["historico"]
        cache.pop("dados", None)
        cache["ger"] = cache.get("ger", 0) + 1   # uma leitura que já estava em andamento não pode repor o velho

    @_rota("admin")
    async def investimentos_obter(request, user, st, pin):
        return _json(await _investimentos_corpo(request))

    @_rota("admin")
    async def investimentos_historico(request, user, st, pin):
        """Compras, vendas e dividendos lidos da planilha; guardados por HISTORICO_TTL_S para não
        reler 4 abas a cada toque (gravar ou "Atualizar agora" descarta o guardado)."""
        cache = request.app["historico"]
        trava = cache.setdefault("trava", asyncio.Lock())   # criada aqui: já dentro do loop (Python 3.9)
        async with trava:
            if "dados" in cache and time.monotonic() - cache["em"] <= HISTORICO_TTL_S:
                return _json(cache["dados"])
            for _ in range(2):   # gravaram no meio da leitura (ger mudou): essa leitura pode estar velha, lê de novo
                ger = cache.get("ger", 0)
                try:
                    dados = await _bg(historico.ler)
                except Exception:
                    logger.exception("Falha ao ler o histórico de investimentos")
                    return _erro("onedrive_erro", "Não consegui ler o histórico agora. Tente de novo em instantes.", 502)
                if cache.get("ger", 0) == ger:
                    cache["dados"], cache["em"] = dados, time.monotonic()
                    break
            return _json(dados)

    @_rota("admin")
    async def investimentos_sincronizar(request, user, st, pin):
        dados = await onedrive.sincronizar()
        if dados is None:
            return _erro("onedrive_erro", "Não foi possível sincronizar agora. Tente de novo em instantes.", 502)
        _guardar_investimentos(request, dados)
        return _json(await _investimentos_corpo(request))

    @_rota("admin")
    async def investimentos_ptax(request, user, st, pin):
        return _json(await _bg(lancamentos.ptax, request.query.get("data")))

    @_rota("admin")
    async def investimentos_lancar(request, user, st, pin):
        d = await _corpo(request)
        cache = request.app["investimentos"]
        r = await _bg(lancamentos.lancar, d, cache.get("portfolio_eua"), cache.get("portfolio_brasil"))
        return _json(await _resposta_lancamento(request, r))

    @_rota("admin")
    async def investimentos_desfazer(request, user, st, pin):
        r = await _bg(lancamentos.desfazer)
        return _json(await _resposta_lancamento(request, r))

    async def _resposta_lancamento(request, r: dict) -> dict:
        """Guarda a leitura nova da planilha (feita na própria gravação) e monta a resposta da tela."""
        _invalidar_historico(request)   # gravou: mesmo que a releitura falhe, o histórico mudou
        dados = r.pop("dados", None)
        if dados is None:   # gravou, mas a releitura falhou: tenta de novo por fora
            dados = await onedrive.sincronizar()
        if dados is not None:
            _guardar_investimentos(request, dados)
        else:
            r.setdefault("avisos", []).append("Gravado, mas não consegui recarregar os totais. Toque em Atualizar agora.")
        r["investimentos"] = await _investimentos_corpo(request)
        return r

    @_rota("admin")
    async def onedrive_estado(request, user, st, pin):
        return _json({
            "configurado": onedrive.configurado(),
            "conectado": onedrive.conectado(),
            "pode_gravar": onedrive.pode_gravar(),   # false = autorizou só leitura; precisa reautorizar
        })

    @_rota("admin")
    async def onedrive_conectar(request, user, st, pin):
        if not onedrive.configurado():
            raise _Requisicao("OneDrive ainda não configurado no servidor.")
        return _json({"url": onedrive.url_autorizacao(_gerar_state())})

    # ── Investimentos dos demais usuários (dados só no bot, em investimentos/<id>.db) ──────────
    # O administrador continua nas rotas /api/admin/* e /api/investimentos, ligadas à planilha.

    def _so_usuario_comum(st):
        if st == "admin":
            return _erro("sem_acesso", "O administrador usa a aba ligada à planilha.", 403)
        return None

    @_rota("acesso")
    async def inv_obter(request, user, st, pin):
        negado = _so_usuario_comum(st)
        if negado is not None:
            return negado
        return _json(await _bg(invest.ler_carteira, user["id"]))

    @_rota("acesso")
    async def inv_historico(request, user, st, pin):
        negado = _so_usuario_comum(st)
        if negado is not None:
            return negado
        return _json(await _bg(invest.ler_historico, user["id"]))

    @_rota("acesso")
    async def inv_ptax(request, user, st, pin):
        negado = _so_usuario_comum(st)
        if negado is not None:
            return negado
        return _json(await _bg(lancamentos.ptax, request.query.get("data")))

    @_rota("acesso")
    async def inv_lancar(request, user, st, pin):
        negado = _so_usuario_comum(st)
        if negado is not None:
            return negado
        r = await _bg(invest.lancar, user["id"], await _corpo(request))
        r["investimentos"] = await _bg(invest.ler_carteira, user["id"])
        return _json(r, 201)

    @_rota("acesso")
    async def inv_excluir(request, user, st, pin):
        negado = _so_usuario_comum(st)
        if negado is not None:
            return negado
        r = await _bg(invest.excluir, user["id"], _id_da_url(request))
        r["investimentos"] = await _bg(invest.ler_carteira, user["id"])
        return _json(r)

    @_rota("acesso")
    async def suporte_enviar(request, user, st, pin):
        """Mensagem da pessoa para o administrador (pedir uma planilha ou um dashboard externo, tirar dúvida…)."""
        texto = str((await _corpo(request)).get("mensagem") or "").strip()
        if not (SUPORTE_MIN <= len(texto) <= SUPORTE_MAX) or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", texto):
            raise _Requisicao(f"Escreva uma mensagem de {SUPORTE_MIN} a {SUPORTE_MAX} caracteres.")
        envios = request.app["suporte"]
        agora = time.monotonic()
        recentes = [t for t in envios.get(user["id"], []) if agora - t < 3600]
        if len(recentes) >= SUPORTE_POR_HORA:
            envios[user["id"]] = recentes
            return _erro("limite", f"Você já enviou {SUPORTE_POR_HORA} mensagens na última hora. Tente de novo mais tarde.", 429)
        recentes.append(agora)   # conta antes de enviar: dois toques juntos não passam do limite
        envios[user["id"]] = recentes
        if not await notificar_suporte(request.app["bot"], user["id"], _nome_exibicao(user), texto):
            recentes.pop()
            return _erro("suporte_indisponivel", "Não consegui enviar agora. Tente de novo em instantes.", 502)
        return _json({"ok": True})

    # O teto do servidor comporta a foto; os corpos JSON continuam limitados a CORPO_MAX_BYTES em _corpo()
    app = web.Application(client_max_size=leitor.ENTRADA_MAX_BYTES + 4096)
    app["authenticate"] = authenticate
    app["bot"] = bot
    app["investimentos"] = investimentos if investimentos is not None else {}
    app["historico"] = {}
    app["suporte"] = {}   # user_id -> instantes (monotonic) das últimas mensagens de suporte

    for caminho in _ARQUIVOS:
        app.router.add_get(caminho, servir_arquivo)
    r = app.router
    r.add_get("/api/me", me)
    r.add_post("/api/acesso/pedir", pedir_acesso)
    r.add_post("/api/pin/definir", pin_definir)
    r.add_post("/api/pin/verificar", pin_verificar)
    r.add_post("/api/pin/alterar", pin_alterar)
    r.add_post("/api/pin/remover", pin_remover)
    r.add_get("/api/dashboard", dashboard)
    r.add_get("/api/previsao", previsao)
    r.add_get("/api/relatorio", relatorio_pdf)
    r.add_post("/api/gastos", lancar)
    r.add_delete("/api/gastos/{id}", excluir_gasto)
    r.add_post("/api/saldo/adicionar", saldo_adicionar)
    r.add_post("/api/saldo/zerar", saldo_zerar)
    r.add_get("/api/lista", lista_obter)
    r.add_post("/api/lista", lista_adicionar)
    r.add_post("/api/lista/lote", lista_adicionar_lote)
    r.add_delete("/api/lista/{id}", lista_remover)
    r.add_post("/api/lista/foto", lista_foto)
    r.add_post("/api/lista/foto-recibo", lista_foto_recibo)
    r.add_post("/api/lista/limpar", lista_limpar)
    r.add_post("/api/lista/finalizar", lista_finalizar)
    r.add_get("/api/receber", receber_listar)
    r.add_post("/api/receber", receber_criar)
    r.add_post("/api/receber/parcelas/{id}/receber", parcela_receber)
    r.add_post("/api/receber/parcelas/{id}/desfazer", parcela_desfazer)
    r.add_delete("/api/receber/{id}", divida_excluir)
    r.add_get("/api/fixas", fixas_listar)
    r.add_post("/api/fixas", fixas_criar)
    r.add_post("/api/fixas/{id}/pausar", fixa_pausar)
    r.add_post("/api/fixas/{id}/retomar", fixa_retomar)
    r.add_delete("/api/fixas/{id}", fixa_excluir)
    r.add_get("/api/admin/usuarios", usuarios_listar)
    r.add_post("/api/admin/cadastro", cadastro_alternar)
    r.add_post("/api/admin/usuarios", usuarios_adicionar)
    r.add_post("/api/admin/usuarios/{id}/{acao}", usuarios_acao)
    r.add_get("/api/investimentos", investimentos_obter)
    r.add_get("/api/admin/investimentos/historico", investimentos_historico)
    r.add_post("/api/admin/investimentos/sincronizar", investimentos_sincronizar)
    r.add_get("/api/admin/investimentos/ptax", investimentos_ptax)
    r.add_post("/api/admin/investimentos/lancar", investimentos_lancar)
    r.add_post("/api/admin/investimentos/desfazer", investimentos_desfazer)
    r.add_get("/api/inv", inv_obter)
    r.add_get("/api/inv/historico", inv_historico)
    r.add_get("/api/inv/ptax", inv_ptax)
    r.add_post("/api/inv/lancar", inv_lancar)
    r.add_delete("/api/inv/{id}", inv_excluir)
    r.add_post("/api/suporte", suporte_enviar)
    r.add_get("/api/admin/onedrive/estado", onedrive_estado)
    r.add_get("/api/admin/onedrive/conectar", onedrive_conectar)
    r.add_get("/oauth/onedrive/callback", onedrive_callback)
    return app


# ─── Integração com o ciclo de vida do bot (post_init / post_shutdown) ────────

async def start_webapp(application) -> None:
    """Sobe o servidor do Mini App junto com o bot. Falha aqui nunca derruba o bot."""
    if not WEBAPP_URL:
        return
    try:
        runner = web.AppRunner(
            build_app(bot=application.bot, investimentos=application.bot_data.setdefault("investimentos_cache", {})),
            access_log=None,
        )
        await runner.setup()
        await web.TCPSite(runner, WEBAPP_HOST, WEBAPP_PORT).start()
        application.bot_data["webapp_runner"] = runner
        try:
            await application.bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="Carteira", web_app=WebAppInfo(url=WEBAPP_URL))
            )
        except Exception:
            logger.exception("Não foi possível definir o botão de menu do Telegram")
        print(f"✅ Mini App em http://{WEBAPP_HOST}:{WEBAPP_PORT} (público: {WEBAPP_URL})")
    except Exception:
        logger.exception("Não foi possível iniciar o Mini App (o bot segue funcionando)")


async def stop_webapp(application) -> None:
    runner = application.bot_data.pop("webapp_runner", None)
    if runner is not None:
        await runner.cleanup()
