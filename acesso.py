"""
Controle de acesso ao Mini App (quem pode entrar e usar uma carteira).

- O administrador é o AUTHORIZED_ID: sempre tem acesso e gerencia os demais.
- Os outros usuários ficam em `gastos/_acesso.db` com status:
    pendente -> pediu acesso e aguarda o administrador
    ativo    -> liberado
    negado   -> recusado (não consegue pedir de novo até o administrador mudar)
- Quem não está na tabela tem o status "sem_acesso".

A identidade (user_id) vem SEMPRE do initData assinado pelo Telegram, nunca do cliente.
"""
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import closing

import wallet
from config import AUTHORIZED_ID

ADMIN_ID = AUTHORIZED_ID
MAX_PENDENTES = 20  # trava contra enxurrada de pedidos de desconhecidos

# Cadastro livre: qualquer conta do Telegram cria a própria carteira sem aprovação.
# O servidor é pequeno, então há teto de usuários e de cadastros por hora; o administrador
# pode fechar o cadastro a qualquer momento (volta ao modo "pedir acesso").
MAX_USUARIOS = 100         # usuários ativos (fora o administrador)
CADASTROS_POR_HORA = 10    # novos usuários na última hora, no total

_CONTROLE = re.compile(r"[\x00-\x1f\x7f]")

# PIN de segurança: 4 a 8 dígitos, guardado só como hash (PBKDF2 com sal individual).
PIN_RE = re.compile(r"[0-9]{4,8}")  # só 0-9 (\d aceitaria dígitos de outros alfabetos)
PIN_MAX_FALHAS = 5        # erros seguidos antes de bloquear
PIN_BLOQUEIO_S = 300      # duração do bloqueio, em segundos
_PIN_ITERACOES = 120_000


def _conn() -> sqlite3.Connection:
    wallet.GASTOS_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(wallet.GASTOS_DIR / "_acesso.db")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usuarios (
            user_id       INTEGER PRIMARY KEY,
            nome          TEXT    NOT NULL DEFAULT '',
            status        TEXT    NOT NULL CHECK (status IN ('pendente', 'ativo', 'negado')),
            criado_em     TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
            atualizado_em TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS config (
            chave TEXT PRIMARY KEY,
            valor TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS uso_ia (
            user_id INTEGER NOT NULL,
            dia     TEXT    NOT NULL,
            qtd     INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, dia)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pins (
            user_id       INTEGER PRIMARY KEY,
            hash          TEXT    NOT NULL,
            sal           TEXT    NOT NULL,
            falhas        INTEGER NOT NULL DEFAULT 0,
            bloqueado_ate REAL    NOT NULL DEFAULT 0,
            atualizado_em TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)
    return conn


def id_valido(user_id) -> bool:
    return isinstance(user_id, int) and not isinstance(user_id, bool) and 0 < user_id < 2 ** 52


def limpar_nome(nome) -> str:
    """Nome para exibição: sem caracteres de controle, espaços normalizados, até 60 caracteres."""
    if not isinstance(nome, str):
        return ""
    return re.sub(r"\s+", " ", _CONTROLE.sub(" ", nome)).strip()[:60]


def status(user_id: int) -> str:
    """'admin' | 'ativo' | 'pendente' | 'negado' | 'sem_acesso'."""
    if user_id == ADMIN_ID:
        return "admin"
    if not id_valido(user_id):
        return "sem_acesso"
    with closing(_conn()) as conn:
        row = conn.execute("SELECT status FROM usuarios WHERE user_id = ?", (user_id,)).fetchone()
    return row[0] if row else "sem_acesso"


def tem_acesso(user_id: int) -> bool:
    return status(user_id) in ("admin", "ativo")


def pedir_acesso(user_id: int, nome: str) -> str:
    """Registra um pedido. Devolve: 'criado' | 'ja_pendente' | 'ja_ativo' | 'negado' | 'limite'."""
    if user_id == ADMIN_ID:
        return "ja_ativo"
    if not id_valido(user_id):
        return "negado"
    nome = limpar_nome(nome)
    with closing(_conn()) as conn, conn:
        row = conn.execute("SELECT status FROM usuarios WHERE user_id = ?", (user_id,)).fetchone()
        if row:
            return {"ativo": "ja_ativo", "pendente": "ja_pendente", "negado": "negado"}[row[0]]
        pendentes = conn.execute("SELECT COUNT(*) FROM usuarios WHERE status = 'pendente'").fetchone()[0]
        if pendentes >= MAX_PENDENTES:
            return "limite"
        conn.execute(
            "INSERT INTO usuarios (user_id, nome, status) VALUES (?, ?, 'pendente')", (user_id, nome)
        )
    return "criado"


def cadastro_aberto() -> bool:
    """Cadastro livre ligado? (padrão: ligado)"""
    with closing(_conn()) as conn:
        row = conn.execute("SELECT valor FROM config WHERE chave = 'cadastro_aberto'").fetchone()
    return row is None or row[0] == "1"


def definir_cadastro(aberto: bool) -> None:
    with closing(_conn()) as conn, conn:
        conn.execute(
            "INSERT INTO config (chave, valor) VALUES ('cadastro_aberto', ?) "
            "ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor",
            ("1" if aberto else "0",),
        )


def cadastrar(user_id: int, nome: str) -> str:
    """Cadastro livre. Devolve: 'criado' | 'ja_ativo' | 'negado' | 'fechado' | 'limite' | 'muitos'.

    Quem foi recusado/bloqueado pelo administrador não consegue se cadastrar de novo.
    Um pedido que estava pendente vira ativo se o cadastro estiver aberto.
    """
    if user_id == ADMIN_ID:
        return "ja_ativo"
    if not id_valido(user_id):
        return "negado"
    nome = limpar_nome(nome)
    with closing(_conn()) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")  # contagem e inserção juntas: cadastros simultâneos não furam o teto
        try:
            row = conn.execute("SELECT status FROM usuarios WHERE user_id = ?", (user_id,)).fetchone()
            if row and row[0] == "ativo":
                resultado = "ja_ativo"
            elif row and row[0] == "negado":
                resultado = "negado"
            else:
                aberto = conn.execute("SELECT valor FROM config WHERE chave = 'cadastro_aberto'").fetchone()
                if aberto is not None and aberto[0] != "1":
                    resultado = "fechado"
                elif conn.execute("SELECT COUNT(*) FROM usuarios WHERE status = 'ativo'").fetchone()[0] >= MAX_USUARIOS:
                    resultado = "limite"
                elif conn.execute(
                    "SELECT COUNT(*) FROM usuarios WHERE criado_em >= datetime('now', 'localtime', '-1 hour')"
                ).fetchone()[0] >= CADASTROS_POR_HORA:
                    resultado = "muitos"
                else:
                    if row:
                        conn.execute(
                            "UPDATE usuarios SET status = 'ativo', nome = COALESCE(NULLIF(?, ''), nome), "
                            "atualizado_em = datetime('now', 'localtime') WHERE user_id = ?", (nome, user_id))
                    else:
                        conn.execute(
                            "INSERT INTO usuarios (user_id, nome, status) VALUES (?, ?, 'ativo')", (user_id, nome))
                    resultado = "criado"
            conn.execute("COMMIT")
            return resultado
        except Exception:
            conn.execute("ROLLBACK")
            raise


def definir(user_id: int, novo_status: str, nome: str = None) -> bool:
    """Admin: muda (ou cria) o status de um usuário. O próprio admin não é gerenciável."""
    if novo_status not in ("pendente", "ativo", "negado"):
        raise ValueError("status inválido")
    if not id_valido(user_id) or user_id == ADMIN_ID:
        return False
    nome = limpar_nome(nome) if nome is not None else None
    with closing(_conn()) as conn, conn:
        existe = conn.execute("SELECT 1 FROM usuarios WHERE user_id = ?", (user_id,)).fetchone()
        if existe:
            conn.execute(
                "UPDATE usuarios SET status = ?, nome = COALESCE(NULLIF(?, ''), nome), "
                "atualizado_em = datetime('now', 'localtime') WHERE user_id = ?",
                (novo_status, nome, user_id),
            )
        else:
            conn.execute(
                "INSERT INTO usuarios (user_id, nome, status) VALUES (?, ?, ?)",
                (user_id, nome or "", novo_status),
            )
    return True


def remover(user_id: int) -> bool:
    """Admin: tira o usuário da lista (os dados da carteira dele continuam no disco)."""
    if not id_valido(user_id) or user_id == ADMIN_ID:
        return False
    with closing(_conn()) as conn, conn:
        return conn.execute("DELETE FROM usuarios WHERE user_id = ?", (user_id,)).rowcount > 0


def listar() -> list:
    with closing(_conn()) as conn:
        rows = conn.execute(
            "SELECT u.user_id, u.nome, u.status, u.criado_em, "
            "       EXISTS (SELECT 1 FROM pins p WHERE p.user_id = u.user_id) "
            "FROM usuarios u "
            "ORDER BY CASE u.status WHEN 'pendente' THEN 0 WHEN 'ativo' THEN 1 ELSE 2 END, u.criado_em DESC"
        ).fetchall()
    return [{"id": i, "nome": n, "status": s, "criado_em": c, "pin": bool(p)} for i, n, s, c, p in rows]


# ─── Limite diário de uso da IA (leitura de etiquetas) ────────────────────────

def reservar_ia(user_id: int, limite_usuario: int, limite_global: int, dia: str = None) -> str:
    """Reserva uma leitura. Devolve 'ok' | 'limite_usuario' | 'limite_global'.

    Conta ANTES de chamar a IA (transação exclusiva: chamadas simultâneas não furam o teto);
    quem chama devolve a reserva com devolver_ia() se o serviço falhar.
    """
    dia = dia or time.strftime("%Y-%m-%d")
    conn = _conn()
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        do_usuario = conn.execute(
            "SELECT qtd FROM uso_ia WHERE user_id = ? AND dia = ?", (user_id, dia)).fetchone()
        do_usuario = do_usuario[0] if do_usuario else 0
        total = conn.execute("SELECT COALESCE(SUM(qtd), 0) FROM uso_ia WHERE dia = ?", (dia,)).fetchone()[0]
        if do_usuario >= limite_usuario:
            resultado = "limite_usuario"
        elif total >= limite_global:
            resultado = "limite_global"
        else:
            conn.execute(
                "INSERT INTO uso_ia (user_id, dia, qtd) VALUES (?, ?, 1) "
                "ON CONFLICT(user_id, dia) DO UPDATE SET qtd = qtd + 1", (user_id, dia))
            resultado = "ok"
        conn.execute("COMMIT")
        return resultado
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def devolver_ia(user_id: int, dia: str = None) -> None:
    dia = dia or time.strftime("%Y-%m-%d")
    with closing(_conn()) as conn, conn:
        conn.execute("UPDATE uso_ia SET qtd = MAX(qtd - 1, 0) WHERE user_id = ? AND dia = ?", (user_id, dia))
        conn.execute("DELETE FROM uso_ia WHERE dia < date(?, '-7 day')", (dia,))  # limpeza de dias antigos


def usadas_ia(user_id: int, dia: str = None) -> int:
    dia = dia or time.strftime("%Y-%m-%d")
    with closing(_conn()) as conn:
        row = conn.execute("SELECT qtd FROM uso_ia WHERE user_id = ? AND dia = ?", (user_id, dia)).fetchone()
    return row[0] if row else 0


# ─── PIN de segurança ─────────────────────────────────────────────────────────

def pin_valido(pin) -> bool:
    return isinstance(pin, str) and PIN_RE.fullmatch(pin) is not None


def _hash_pin(pin: str, sal: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), sal, _PIN_ITERACOES).hex()


def tem_pin(user_id: int) -> bool:
    if not id_valido(user_id):
        return False
    with closing(_conn()) as conn:
        return conn.execute("SELECT 1 FROM pins WHERE user_id = ?", (user_id,)).fetchone() is not None


def definir_pin(user_id: int, pin: str) -> bool:
    """Cria ou troca o PIN (quem chama já conferiu a permissão). False se PIN/ID inválidos."""
    if not id_valido(user_id) or not pin_valido(pin):
        return False
    sal = secrets.token_bytes(16)
    with closing(_conn()) as conn, conn:
        conn.execute(
            "INSERT INTO pins (user_id, hash, sal) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET hash = excluded.hash, sal = excluded.sal, "
            "falhas = 0, bloqueado_ate = 0, atualizado_em = datetime('now', 'localtime')",
            (user_id, _hash_pin(pin, sal), sal.hex()),
        )
    return True


def remover_pin(user_id: int) -> bool:
    """Apaga o PIN (reset). Usado pelo administrador e pelo script resetar_pin.py."""
    if not id_valido(user_id):
        return False
    with closing(_conn()) as conn, conn:
        return conn.execute("DELETE FROM pins WHERE user_id = ?", (user_id,)).rowcount > 0


def verificar_pin(user_id: int, pin, agora: float = None) -> tuple:
    """Confere o PIN. Devolve ('ok'|'errado'|'bloqueado'|'sem_pin', número).

    'errado' traz as tentativas restantes; 'bloqueado' traz os segundos até liberar.
    Depois de PIN_MAX_FALHAS erros seguidos a conta fica bloqueada por PIN_BLOQUEIO_S
    (mesmo que o PIN certo seja digitado nesse período). A checagem roda numa transação
    exclusiva para que tentativas simultâneas não driblem o contador.
    """
    if not id_valido(user_id):
        return "sem_pin", 0
    agora = time.time() if agora is None else agora
    conn = _conn()
    conn.isolation_level = None  # transação manual
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT hash, sal, falhas, bloqueado_ate FROM pins WHERE user_id = ?", (user_id,)
        ).fetchone()
        if not row:
            conn.execute("COMMIT")
            return "sem_pin", 0
        hash_ok, sal, falhas, bloqueado_ate = row
        if bloqueado_ate > agora:
            conn.execute("COMMIT")
            return "bloqueado", int(bloqueado_ate - agora) + 1

        tentativa = pin if isinstance(pin, str) else ""
        acertou = pin_valido(tentativa) and hmac.compare_digest(
            _hash_pin(tentativa, bytes.fromhex(sal)), hash_ok
        )
        if acertou:
            conn.execute("UPDATE pins SET falhas = 0, bloqueado_ate = 0 WHERE user_id = ?", (user_id,))
            conn.execute("COMMIT")
            return "ok", 0

        falhas += 1
        if falhas >= PIN_MAX_FALHAS:
            conn.execute(
                "UPDATE pins SET falhas = 0, bloqueado_ate = ? WHERE user_id = ?",
                (agora + PIN_BLOQUEIO_S, user_id),
            )
            conn.execute("COMMIT")
            return "bloqueado", PIN_BLOQUEIO_S
        conn.execute("UPDATE pins SET falhas = ? WHERE user_id = ?", (falhas, user_id))
        conn.execute("COMMIT")
        return "errado", PIN_MAX_FALHAS - falhas
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()
