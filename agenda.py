"""
Agenda da carteira: dívidas a receber (parcelas mensais) e contas fixas (despesas recorrentes).

- A receber: "Fulano me deve R$ 200 por mês, em 6 vezes, a partir de 15/12". Todas as parcelas
  são criadas de uma vez; cada uma é marcada como recebida à mão (o saldo NÃO muda).
- Contas fixas: despesas que se repetem todo mês num dia fixo (aluguel, assinatura). O bot
  lança o gasto sozinho no dia e abate do saldo, sem precisar lançar todo mês.
- Avisos: uma vez por dia (09:00, horário do servidor) o bot manda uma mensagem por parcela que
  venceu e ainda não foi avisada, com o botão "Recebido", e confirma as contas fixas lançadas.

Este módulo não conhece o Telegram nas funções de dados (usadas pelo Mini App); só o agendador
e o botão "Recebido" falam com o bot. Cada usuário só mexe no próprio banco.
"""
import asyncio
import calendar
import logging
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden

import acesso
import wallet
from config import TZ_NAME
from wallet import CATEGORIAS, ErroValidacao, _fmt

logger = logging.getLogger(__name__)

DIVIDAS_MAX = 100          # dívidas por usuário
PARCELAS_MAX = 120         # parcelas por dívida (10 anos)
FIXAS_MAX = 50             # contas fixas por usuário
AVISO_HORA = 9             # hora local do aviso diário
AVISOS_INDIVIDUAIS_MAX = 10  # acima disso, o excedente vai num resumo único (evita enxurrada)
PRIMEIRO_VENC_MAX_DIAS = 3650


# ─── Datas ────────────────────────────────────────────────────────────────────

def agora() -> datetime:
    """Agora no fuso configurado (TZ_NAME) ou, sem ele, no horário local do servidor."""
    if TZ_NAME:
        try:
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo(TZ_NAME))
        except Exception:
            logger.warning("TZ_NAME %r inválido; usando o horário local do servidor", TZ_NAME)
    return datetime.now()


def hoje() -> date:
    return agora().date()


def somar_meses(d: date, n: int) -> date:
    """Soma n meses mantendo o dia (31/01 + 1 mês = 28/02 ou 29/02)."""
    indice = d.month - 1 + n
    ano, mes = d.year + indice // 12, indice % 12 + 1
    return date(ano, mes, min(d.day, calendar.monthrange(ano, mes)[1]))


def _dia_efetivo(dia: int, ano: int, mes: int) -> int:
    return min(dia, calendar.monthrange(ano, mes)[1])


def _mes_chave(d: date) -> str:
    return d.strftime("%Y-%m")


def _data_br(iso: str) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[0:4]}"


# ─── Banco ────────────────────────────────────────────────────────────────────

def _conn(user_id: int):
    """Conexão do usuário com as tabelas da agenda garantidas (vêm junto do banco dele)."""
    conn = wallet._get_conn(user_id)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dividas (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            pessoa        TEXT    NOT NULL,
            descricao     TEXT    NOT NULL DEFAULT '',
            valor_parcela REAL    NOT NULL,
            total_parcelas INTEGER NOT NULL,
            criada_em     TEXT    NOT NULL DEFAULT (date('now', 'localtime'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS parcelas (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            divida_id   INTEGER NOT NULL,
            numero      INTEGER NOT NULL,
            vencimento  TEXT    NOT NULL,
            valor       REAL    NOT NULL,
            recebida_em TEXT,
            avisada_em  TEXT,
            somada_saldo INTEGER NOT NULL DEFAULT 0
        )
    """)
    # Bancos criados antes da escolha "somar ao saldo": acrescenta a coluna sem perder dados
    if "somada_saldo" not in {r[1] for r in conn.execute("PRAGMA table_info(parcelas)")}:
        try:
            conn.execute("ALTER TABLE parcelas ADD COLUMN somada_saldo INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # outra conexão acabou de criar a coluna
    conn.execute("CREATE INDEX IF NOT EXISTS ix_parcelas_divida ON parcelas (divida_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fixas (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            descricao  TEXT    NOT NULL,
            categoria  TEXT    NOT NULL,
            valor      REAL    NOT NULL,
            dia        INTEGER NOT NULL CHECK (dia BETWEEN 1 AND 31),
            ativa      INTEGER NOT NULL DEFAULT 1,
            ultimo_mes TEXT,
            criada_em  TEXT    NOT NULL DEFAULT (date('now', 'localtime'))
        )
    """)
    conn.commit()
    return conn


def _data_vencimento(v, hoje_: date) -> date:
    if not isinstance(v, str) or len(v) != 10:
        raise ErroValidacao("Data de vencimento inválida.")
    try:
        d = date.fromisoformat(v)
    except ValueError:
        raise ErroValidacao("Data de vencimento inválida.")
    if d < date(2000, 1, 1) or d > hoje_ + timedelta(days=PRIMEIRO_VENC_MAX_DIAS):
        raise ErroValidacao("Data de vencimento fora do intervalo permitido.")
    return d


# ─── A receber ────────────────────────────────────────────────────────────────

def listar_dividas(user_id: int, hoje_: date = None) -> dict:
    hoje_ = hoje_ or hoje()
    hoje_iso = hoje_.isoformat()
    with closing(_conn(user_id)) as conn:
        dividas = conn.execute(
            "SELECT id, pessoa, descricao, valor_parcela, total_parcelas FROM dividas ORDER BY id"
        ).fetchall()
        parcelas = conn.execute(
            "SELECT id, divida_id, numero, vencimento, valor, recebida_em, somada_saldo "
            "FROM parcelas ORDER BY divida_id, numero"
        ).fetchall()
        saldo = wallet._saldo_atual(conn)

    por_divida = {}
    for pid, did, num, venc, valor, rec, somada in parcelas:
        por_divida.setdefault(did, []).append(
            {"id": pid, "numero": num, "vencimento": venc, "valor": round(valor, 2), "recebida": rec is not None,
             "somada": bool(somada)}
        )

    resultado, em_aberto, atrasado = [], 0.0, 0.0
    for did, pessoa, desc, valor_parcela, total in dividas:
        ps = por_divida.get(did, [])
        abertas = [p for p in ps if not p["recebida"]]
        restante = round(sum(p["valor"] for p in abertas), 2)
        em_aberto += restante
        atrasado += sum(p["valor"] for p in abertas if p["vencimento"] < hoje_iso)
        if not abertas:
            status, proximo = "quitada", None
        else:
            proximo = min(p["vencimento"] for p in abertas)
            status = "atrasada" if proximo < hoje_iso else ("hoje" if proximo == hoje_iso else "futura")
        resultado.append({
            "id": did, "pessoa": pessoa, "descricao": desc, "valor_parcela": round(valor_parcela, 2),
            "total_parcelas": total, "recebidas": len(ps) - len(abertas), "restante": restante,
            "proximo_vencimento": proximo, "status": status, "parcelas": ps,
        })
    return {
        "hoje": hoje_iso, "em_aberto": round(em_aberto, 2), "atrasado": round(atrasado, 2),
        "saldo": saldo, "limite_parcelas": PARCELAS_MAX, "dividas": resultado,
    }


def criar_divida(user_id: int, pessoa, descricao, valor_parcela, parcelas, primeiro_vencimento,
                 hoje_: date = None) -> dict:
    hoje_ = hoje_ or hoje()
    pessoa = wallet._texto(pessoa, "Informe o nome da pessoa.", 60, obrigatorio=True)
    descricao = wallet._texto(descricao, "", 100)
    valor = wallet._valor(valor_parcela, "Valor da parcela")
    n = wallet._inteiro(parcelas, 1, PARCELAS_MAX, "Número de parcelas")
    primeiro = _data_vencimento(primeiro_vencimento, hoje_)

    with closing(_conn(user_id)) as conn, conn:
        if conn.execute("SELECT COUNT(*) FROM dividas").fetchone()[0] >= DIVIDAS_MAX:
            raise ErroValidacao(f"Você já tem o máximo de {DIVIDAS_MAX} dívidas. Exclua alguma antiga.")
        cur = conn.execute(
            "INSERT INTO dividas (pessoa, descricao, valor_parcela, total_parcelas) VALUES (?, ?, ?, ?)",
            (pessoa, descricao, valor, n),
        )
        did = cur.lastrowid
        for i in range(n):
            venc = somar_meses(primeiro, i)
            # Parcelas que já estavam vencidas ao cadastrar não geram aviso (evita enxurrada de mensagens)
            avisada = hoje_.isoformat() if venc < hoje_ else None
            conn.execute(
                "INSERT INTO parcelas (divida_id, numero, vencimento, valor, avisada_em) VALUES (?, ?, ?, ?, ?)",
                (did, i + 1, venc.isoformat(), valor, avisada),
            )
    return listar_dividas(user_id, hoje_)


def receber_parcela(user_id: int, parcela_id, hoje_: date = None, somar_saldo: bool = False) -> dict:
    """Marca a parcela como recebida. Quem usa escolhe, a cada recebimento, se o valor soma no saldo.

    Devolve dados para a mensagem de confirmação (inclui o saldo atual). O que foi somado fica
    registrado na parcela, para o "desfazer" poder tirar o mesmo valor do saldo.
    """
    hoje_ = hoje_ or hoje()
    if not isinstance(somar_saldo, bool):
        raise ErroValidacao("Opção de saldo inválida.")
    pid = wallet._inteiro(parcela_id, 1, 2 ** 53, "Parcela")
    with closing(_conn(user_id)) as conn, conn:
        row = conn.execute(
            "SELECT p.recebida_em, p.numero, p.valor, d.pessoa, d.total_parcelas "
            "FROM parcelas p JOIN dividas d ON d.id = p.divida_id WHERE p.id = ?", (pid,)
        ).fetchone()
        if not row:
            raise ErroValidacao("Parcela não encontrada.")
        if row[0] is not None:
            raise ErroValidacao("Esta parcela já foi marcada como recebida.")
        conn.execute(
            "UPDATE parcelas SET recebida_em = ?, somada_saldo = ? WHERE id = ?",
            (hoje_.isoformat(), 1 if somar_saldo else 0, pid),
        )
        if somar_saldo:
            conn.execute("UPDATE saldo SET valor = valor + ? WHERE id = 1", (row[2],))
        saldo = wallet._saldo_atual(conn)
    return {"numero": row[1], "valor": round(row[2], 2), "pessoa": row[3], "total": row[4],
            "somada": somar_saldo, "saldo": saldo}


def desfazer_parcela(user_id: int, parcela_id, hoje_: date = None) -> dict:
    hoje_ = hoje_ or hoje()
    pid = wallet._inteiro(parcela_id, 1, 2 ** 53, "Parcela")
    with closing(_conn(user_id)) as conn, conn:
        row = conn.execute(
            "SELECT recebida_em, vencimento, valor, somada_saldo FROM parcelas WHERE id = ?", (pid,)
        ).fetchone()
        if not row:
            raise ErroValidacao("Parcela não encontrada.")
        if row[0] is None:
            raise ErroValidacao("Esta parcela não está marcada como recebida.")
        # Se já venceu, não reenvia aviso de algo que o usuário viu e resolveu
        conn.execute(
            "UPDATE parcelas SET recebida_em = NULL, somada_saldo = 0, "
            "avisada_em = CASE WHEN vencimento <= ? THEN COALESCE(avisada_em, ?) ELSE avisada_em END "
            "WHERE id = ?", (hoje_.isoformat(), hoje_.isoformat(), pid),
        )
        if row[3]:  # o valor tinha sido somado ao saldo: tira de volta
            conn.execute("UPDATE saldo SET valor = valor - ? WHERE id = 1", (row[2],))
    return listar_dividas(user_id, hoje_)


def excluir_divida(user_id: int, divida_id, hoje_: date = None) -> dict:
    did = wallet._inteiro(divida_id, 1, 2 ** 53, "Dívida")
    with closing(_conn(user_id)) as conn, conn:
        if not conn.execute("SELECT 1 FROM dividas WHERE id = ?", (did,)).fetchone():
            raise ErroValidacao("Dívida não encontrada.")
        conn.execute("DELETE FROM parcelas WHERE divida_id = ?", (did,))
        conn.execute("DELETE FROM dividas WHERE id = ?", (did,))
    return listar_dividas(user_id, hoje_)


# ─── Contas fixas ─────────────────────────────────────────────────────────────

def _proximo_lancamento(dia: int, ativa: bool, ultimo_mes, hoje_: date):
    """Data (ISO) do próximo lançamento automático, ou None se pausada."""
    if not ativa:
        return None
    mes_atual = _mes_chave(hoje_)
    if ultimo_mes != mes_atual:
        alvo = date(hoje_.year, hoje_.month, _dia_efetivo(dia, hoje_.year, hoje_.month))
        if alvo >= hoje_:
            return alvo.isoformat()
        # o dia deste mês já passou e não foi lançado (ex.: bot parado): lança no próximo ciclo
        return hoje_.isoformat()
    proximo = somar_meses(date(hoje_.year, hoje_.month, 1), 1)
    return date(proximo.year, proximo.month, _dia_efetivo(dia, proximo.year, proximo.month)).isoformat()


def listar_fixas(user_id: int, hoje_: date = None) -> dict:
    hoje_ = hoje_ or hoje()
    with closing(_conn(user_id)) as conn:
        rows = conn.execute(
            "SELECT id, descricao, categoria, valor, dia, ativa, ultimo_mes FROM fixas ORDER BY ativa DESC, dia, id"
        ).fetchall()
    return {
        "hoje": hoje_.isoformat(),
        "limite": FIXAS_MAX,
        "fixas": [
            {"id": i, "descricao": d, "categoria": c, "rotulo": CATEGORIAS.get(c, c), "valor": round(v, 2),
             "dia": dia, "ativa": bool(a), "ultimo_mes": um,
             "proximo": _proximo_lancamento(dia, bool(a), um, hoje_)}
            for i, d, c, v, dia, a, um in rows
        ],
        "total_mensal": round(sum(r[3] for r in rows if r[5]), 2),
    }


def criar_fixa(user_id: int, descricao, categoria, valor, dia, hoje_: date = None) -> dict:
    hoje_ = hoje_ or hoje()
    desc = wallet._texto(descricao, "Informe a descrição da conta.", 80, obrigatorio=True)
    cat, val = wallet._categoria(categoria), wallet._valor(valor)
    dia = wallet._inteiro(dia, 1, 31, "Dia do mês")
    with closing(_conn(user_id)) as conn, conn:
        if conn.execute("SELECT COUNT(*) FROM fixas").fetchone()[0] >= FIXAS_MAX:
            raise ErroValidacao(f"Você já tem o máximo de {FIXAS_MAX} contas fixas.")
        # Se o dia deste mês já passou, a 1ª cobrança é no mês que vem (não lança retroativo)
        ultimo = _mes_chave(hoje_) if _dia_efetivo(dia, hoje_.year, hoje_.month) < hoje_.day else None
        conn.execute(
            "INSERT INTO fixas (descricao, categoria, valor, dia, ultimo_mes) VALUES (?, ?, ?, ?, ?)",
            (desc, cat, val, dia, ultimo),
        )
    return listar_fixas(user_id, hoje_)


def alternar_fixa(user_id: int, fixa_id, ativar: bool, hoje_: date = None) -> dict:
    hoje_ = hoje_ or hoje()
    fid = wallet._inteiro(fixa_id, 1, 2 ** 53, "Conta fixa")
    with closing(_conn(user_id)) as conn, conn:
        row = conn.execute("SELECT dia FROM fixas WHERE id = ?", (fid,)).fetchone()
        if not row:
            raise ErroValidacao("Conta fixa não encontrada.")
        if ativar:
            # Ao retomar depois do dia no mês corrente, não lança retroativo: espera o mês que vem
            passou = _dia_efetivo(row[0], hoje_.year, hoje_.month) < hoje_.day
            conn.execute(
                "UPDATE fixas SET ativa = 1, ultimo_mes = CASE WHEN ? THEN ? ELSE ultimo_mes END WHERE id = ?",
                (1 if passou else 0, _mes_chave(hoje_), fid),
            )
        else:
            conn.execute("UPDATE fixas SET ativa = 0 WHERE id = ?", (fid,))
    return listar_fixas(user_id, hoje_)


def excluir_fixa(user_id: int, fixa_id, hoje_: date = None) -> dict:
    fid = wallet._inteiro(fixa_id, 1, 2 ** 53, "Conta fixa")
    with closing(_conn(user_id)) as conn, conn:
        if conn.execute("DELETE FROM fixas WHERE id = ?", (fid,)).rowcount == 0:
            raise ErroValidacao("Conta fixa não encontrada.")
    return listar_fixas(user_id, hoje_)


# ─── Processamento diário (um usuário) ────────────────────────────────────────

def processar_usuario(user_id: int, hoje_: date = None) -> dict:
    """Lança as contas fixas do dia e levanta as parcelas vencidas ainda não avisadas.

    Idempotente: cada conta fixa lança no máximo uma vez por mês (campo ultimo_mes) e o aviso
    de cada parcela só é dado como feito depois que a mensagem sai (marcar_avisadas).
    """
    hoje_ = hoje_ or hoje()
    mes = _mes_chave(hoje_)
    lancadas = []
    with closing(_conn(user_id)) as conn, conn:
        for fid, desc, cat, valor, dia, ultimo in conn.execute(
            "SELECT id, descricao, categoria, valor, dia, ultimo_mes FROM fixas WHERE ativa = 1 ORDER BY id"
        ).fetchall():
            if ultimo == mes or hoje_.day < _dia_efetivo(dia, hoje_.year, hoje_.month):
                continue
            try:
                wallet._checar_limite_gastos(conn)
            except ErroValidacao:
                logger.warning("Usuário %s no teto de lançamentos; conta fixa %s não lançada", user_id, fid)
                continue
            data = date(hoje_.year, hoje_.month, _dia_efetivo(dia, hoje_.year, hoje_.month)).isoformat()
            conn.execute(
                "INSERT INTO gastos (categoria, valor, descricao, data) VALUES (?, ?, ?, ?)",
                (cat, valor, f"{desc} (conta fixa)"[:200], data),
            )
            conn.execute("UPDATE saldo SET valor = valor - ? WHERE id = 1", (valor,))
            conn.execute("UPDATE fixas SET ultimo_mes = ? WHERE id = ?", (mes, fid))
            lancadas.append({"descricao": desc, "categoria": cat, "valor": round(valor, 2),
                             "saldo": wallet._saldo_atual(conn)})
        devidas = conn.execute(
            "SELECT p.id, d.pessoa, d.descricao, p.numero, d.total_parcelas, p.valor, p.vencimento "
            "FROM parcelas p JOIN dividas d ON d.id = p.divida_id "
            "WHERE p.recebida_em IS NULL AND p.avisada_em IS NULL AND p.vencimento <= ? "
            "ORDER BY p.vencimento, p.id", (hoje_.isoformat(),),
        ).fetchall()
    return {
        "lancadas": lancadas,
        "devidas": [
            {"id": i, "pessoa": p, "descricao": d, "numero": n, "total": t, "valor": round(v, 2), "vencimento": venc}
            for i, p, d, n, t, v, venc in devidas
        ],
    }


def marcar_avisadas(user_id: int, ids: list, hoje_: date = None) -> None:
    hoje_ = hoje_ or hoje()
    if not ids:
        return
    with closing(_conn(user_id)) as conn, conn:
        conn.executemany(
            "UPDATE parcelas SET avisada_em = ? WHERE id = ? AND avisada_em IS NULL",
            [(hoje_.isoformat(), i) for i in ids],
        )


def ids_com_carteira() -> list:
    """Administrador + usuários ativos que já têm banco (quem nunca abriu o app não tem o que processar)."""
    ids = [acesso.ADMIN_ID] + [u["id"] for u in acesso.listar() if u["status"] == "ativo"]
    return [i for i in ids if (wallet.GASTOS_DIR / f"{i}.db").exists()]


# ─── Previsão ─────────────────────────────────────────────────────────────────

MEDIA_MESES = 3  # janela de meses usada para estimar o gasto variável do mês seguinte


def previsao_mes_seguinte(user_id: int, hoje_: date = None) -> dict:
    """Estimativa pro mês seguinte: saldo + a receber (parcelas) - contas fixas - média de gastos variáveis.

    Não existe um registro de receita no app (só o saldo, um número só, sem histórico de data);
    por isso isto é uma estimativa a partir do que já existe, não uma previsão exata.
    """
    hoje_ = hoje_ or hoje()
    prox = somar_meses(date(hoje_.year, hoje_.month, 1), 1)
    fim = somar_meses(prox, 1)

    fixas = listar_fixas(user_id, hoje_)
    dash = wallet.dashboard_data(user_id, hoje_.month, hoje_.year)
    anteriores = dash["historico"][:-1][-MEDIA_MESES:]  # até N meses completos antes do atual
    media_variavel = round(sum(m["total"] for m in anteriores) / len(anteriores), 2) if anteriores else 0.0

    with closing(_conn(user_id)) as conn:
        receber = conn.execute(
            "SELECT COALESCE(SUM(valor), 0) FROM parcelas "
            "WHERE recebida_em IS NULL AND vencimento >= ? AND vencimento < ?",
            (prox.isoformat(), fim.isoformat()),
        ).fetchone()[0]
        saldo = wallet._saldo_atual(conn)

    receber_previsto = round(receber, 2)
    despesas_previstas = round(fixas["total_mensal"] + media_variavel, 2)
    return {
        "mes": prox.month, "ano": prox.year, "mes_nome": wallet._mes_nome(prox.month, prox.year),
        "saldo_atual": round(saldo, 2),
        "contas_fixas": fixas["total_mensal"],
        "media_gastos_variaveis": media_variavel,
        "receber_previsto": receber_previsto,
        "despesas_previstas": despesas_previstas,
        "previsao": round(saldo + receber_previsto - despesas_previstas, 2),
        "meses_usados_media": len(anteriores),
    }


# ─── Mensagens e agendador ────────────────────────────────────────────────────

def texto_parcela(p: dict, hoje_: date) -> str:
    linhas = [f"💵 {'Hoje vence' if p['vencimento'] == hoje_.isoformat() else 'Venceu'}: "
              f"{p['pessoa']} deve {_fmt(p['valor'])}"]
    if p["descricao"]:
        linhas.append(p["descricao"])
    detalhe = f"Parcela {p['numero']}/{p['total']}"
    if p["vencimento"] != hoje_.isoformat():
        detalhe += f" · vencimento {_data_br(p['vencimento'])}"
    linhas.append(detalhe)
    return "\n".join(linhas)


def texto_fixa(f: dict) -> str:
    return (f"🔁 Conta fixa lançada: {f['descricao']} — {_fmt(f['valor'])} "
            f"({CATEGORIAS.get(f['categoria'], f['categoria'])}).\n💳 Saldo atual: {_fmt(f['saldo'])}")


async def _bg(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


async def _enviar(bot, user_id: int, texto: str, teclado=None) -> str:
    """'ok' | 'inalcancavel' (usuário nunca iniciou/bloqueou o bot: não adianta insistir) | 'erro' (tentar de novo)."""
    try:
        await bot.send_message(user_id, texto, reply_markup=teclado)
        return "ok"
    except (Forbidden, BadRequest) as e:
        logger.info("Mensagem para %s não entregável (%s)", user_id, e)
        return "inalcancavel"
    except Exception:
        logger.exception("Falha ao enviar mensagem para %s", user_id)
        return "erro"


async def executar(bot, hoje_: date = None) -> dict:
    """Roda o ciclo para todos os usuários. Falha de um usuário não afeta os outros."""
    hoje_ = hoje_ or hoje()
    resumo = {"usuarios": 0, "fixas": 0, "avisos": 0}
    for uid in await _bg(ids_com_carteira):
        try:
            res = await _bg(processar_usuario, uid, hoje_)
        except Exception:
            logger.exception("Falha ao processar a agenda do usuário %s", uid)
            continue
        resumo["usuarios"] += 1
        for f in res["lancadas"]:
            resumo["fixas"] += 1
            await _enviar(bot, uid, texto_fixa(f))

        devidas = res["devidas"]
        entregues = []
        for p in devidas[:AVISOS_INDIVIDUAIS_MAX]:
            teclado = InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Recebi e somar ao saldo", callback_data=f"rec_{p['id']}_s")],
                [InlineKeyboardButton("✅ Recebi, sem somar ao saldo", callback_data=f"rec_{p['id']}_n")],
            ])
            if await _enviar(bot, uid, texto_parcela(p, hoje_), teclado) != "erro":
                entregues.append(p["id"])
        resto = devidas[AVISOS_INDIVIDUAIS_MAX:]
        if resto:
            linhas = [f"💵 Mais {len(resto)} parcela(s) a receber venceram:"]
            linhas += [f"• {p['pessoa']} — {_fmt(p['valor'])} ({p['numero']}/{p['total']}, {_data_br(p['vencimento'])})"
                       for p in resto[:20]]
            if len(resto) > 20:
                linhas.append(f"… e mais {len(resto) - 20}. Veja todas na aba Agenda do app.")
            if await _enviar(bot, uid, "\n".join(linhas)) != "erro":
                entregues += [p["id"] for p in resto]
        resumo["avisos"] += len(entregues)
        if entregues:
            await _bg(marcar_avisadas, uid, entregues, hoje_)
    return resumo


def proxima_execucao(agora_: datetime) -> datetime:
    alvo = agora_.replace(hour=AVISO_HORA, minute=0, second=0, microsecond=0)
    return alvo if agora_ < alvo else alvo + timedelta(days=1)


async def ciclo_diario(bot) -> None:
    """Roda uma vez logo após o bot subir (recupera o que ficou pendente) e depois todo dia às 09:00."""
    await asyncio.sleep(45)
    while True:
        try:
            resumo = await executar(bot)
            logger.info("Agenda processada: %s", resumo)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Falha no ciclo diário da agenda")
        a = agora()
        await asyncio.sleep(max(60.0, (proxima_execucao(a) - a).total_seconds()))


async def iniciar_agenda(application) -> None:
    application.bot_data["agenda_task"] = asyncio.create_task(ciclo_diario(application.bot))


async def parar_agenda(application) -> None:
    tarefa = application.bot_data.pop("agenda_task", None)
    if tarefa is not None:
        tarefa.cancel()
        try:
            await tarefa
        except asyncio.CancelledError:
            pass


async def handle_recebido_callback(update, context) -> None:
    """Botões do aviso: rec_<id>_s (recebi e soma no saldo) e rec_<id>_n (recebi, sem somar).

    Marca a parcela do PRÓPRIO usuário (o ID vem do Telegram). `rec_<id>` sem sufixo é de mensagens
    antigas e vale como "sem somar".
    """
    q = update.callback_query
    uid = q.from_user.id
    if not await _bg(acesso.tem_acesso, uid):
        await q.answer("Sem acesso.", show_alert=True)
        return
    partes = q.data[len("rec_"):].split("_")
    somar = len(partes) > 1 and partes[1] == "s"
    try:
        r = await _bg(receber_parcela, uid, int(partes[0]), None, somar)
    except ErroValidacao as e:
        await q.answer(str(e), show_alert=True)
        return
    await q.answer("Marcado como recebido!")
    texto = f"✅ Recebido: {r['pessoa']} — {_fmt(r['valor'])} (parcela {r['numero']}/{r['total']})"
    texto += f"\n💳 Somado ao saldo. Saldo atual: {_fmt(r['saldo'])}" if r["somada"] else "\nSaldo não alterado."
    await q.edit_message_text(texto)
