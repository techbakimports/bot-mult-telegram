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
import re
import sqlite3
from contextlib import closing

import wallet
from config import AUTHORIZED_ID

ADMIN_ID = AUTHORIZED_ID
MAX_PENDENTES = 20  # trava contra enxurrada de pedidos de desconhecidos

_CONTROLE = re.compile(r"[\x00-\x1f\x7f]")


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
            "SELECT user_id, nome, status, criado_em FROM usuarios "
            "ORDER BY CASE status WHEN 'pendente' THEN 0 WHEN 'ativo' THEN 1 ELSE 2 END, criado_em DESC"
        ).fetchall()
    return [{"id": i, "nome": n, "status": s, "criado_em": c} for i, n, s, c in rows]
