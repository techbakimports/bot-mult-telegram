"""
Carteira de gastos — um banco SQLite por usuário em gastos/<user_id>.db
"""
import math
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

GASTOS_DIR = Path("gastos")

CATEGORIAS = {
    "alimentacao": "🍔 Alimentação",
    "transporte":  "🚗 Transporte",
    "saude":       "🏥 Saúde",
    "lazer":       "🎮 Lazer",
    "moradia":     "🏠 Moradia",
    "outros":      "📦 Outros",
}

MESES_PT = [
    "", "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]


# ─── DB ──────────────────────────────────────────────────────────────────────

def _get_conn(user_id: int) -> sqlite3.Connection:
    GASTOS_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(GASTOS_DIR / f"{user_id}.db")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS gastos (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            categoria TEXT    NOT NULL,
            valor     REAL    NOT NULL,
            descricao TEXT    DEFAULT '',
            data      TEXT    DEFAULT (date('now', 'localtime'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS saldo (
            id    INTEGER PRIMARY KEY CHECK (id = 1),
            valor REAL    NOT NULL DEFAULT 0
        )
    """)
    conn.execute("INSERT OR IGNORE INTO saldo (id, valor) VALUES (1, 0)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS lista_compras (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            nome       TEXT    NOT NULL,
            valor_unit REAL    NOT NULL,
            quantidade INTEGER NOT NULL DEFAULT 1,
            subtotal   REAL    NOT NULL
        )
    """)
    conn.commit()
    return conn


def _lancar(user_id: int, categoria: str, valor: float, descricao: str) -> int:
    with _get_conn(user_id) as conn:
        cur = conn.execute(
            "INSERT INTO gastos (categoria, valor, descricao) VALUES (?, ?, ?)",
            (categoria, valor, descricao),
        )
        return cur.lastrowid


def _listar(user_id: int, mes: int, ano: int) -> list:
    with _get_conn(user_id) as conn:
        return conn.execute(
            """SELECT id, categoria, valor, descricao, data
               FROM gastos
               WHERE strftime('%m', data) = ? AND strftime('%Y', data) = ?
               ORDER BY data DESC, id DESC
               LIMIT 20""",
            (f"{mes:02d}", str(ano)),
        ).fetchall()


def _resumo(user_id: int, mes: int, ano: int) -> list:
    with _get_conn(user_id) as conn:
        return conn.execute(
            """SELECT categoria, SUM(valor)
               FROM gastos
               WHERE strftime('%m', data) = ? AND strftime('%Y', data) = ?
               GROUP BY categoria
               ORDER BY SUM(valor) DESC""",
            (f"{mes:02d}", str(ano)),
        ).fetchall()


def _mes_anterior(mes: int, ano: int) -> tuple:
    return (12, ano - 1) if mes == 1 else (mes - 1, ano)


def dashboard_data(user_id: int, mes: int, ano: int) -> dict:
    """Dados do dashboard (Mini App) para o mês/ano pedido. Somente leitura."""
    filtro ="strftime('%m', data) = ? AND strftime('%Y', data) = ?"
    par = (f"{mes:02d}", str(ano))

    with _get_conn(user_id) as conn:
        saldo = conn.execute("SELECT valor FROM saldo WHERE id = 1").fetchone()[0]

        por_categoria = conn.execute(
            f"SELECT categoria, SUM(valor) FROM gastos WHERE {filtro} "
            "GROUP BY categoria ORDER BY SUM(valor) DESC", par,
        ).fetchall()

        por_dia = conn.execute(
            f"SELECT CAST(strftime('%d', data) AS INTEGER), SUM(valor) FROM gastos "
            f"WHERE {filtro} GROUP BY 1 ORDER BY 1", par,
        ).fetchall()

        gastos = conn.execute(
            f"SELECT id, categoria, valor, descricao, data FROM gastos WHERE {filtro} "
            "ORDER BY data DESC, id DESC LIMIT 500", par,
        ).fetchall()

        # Últimos 6 meses terminando no mês pedido (do mais antigo ao mais novo)
        meses = []
        m, a = mes, ano
        for _ in range(6):
            meses.append((m, a))
            m, a = _mes_anterior(m, a)
        meses.reverse()
        historico = []
        for m, a in meses:
            total = conn.execute(
                "SELECT COALESCE(SUM(valor), 0) FROM gastos "
                "WHERE strftime('%m', data) = ? AND strftime('%Y', data) = ?",
                (f"{m:02d}", str(a)),
            ).fetchone()[0]
            historico.append({"mes": m, "ano": a, "rotulo": MESES_PT[m][:3], "total": round(total, 2)})

    total_mes = round(sum(v for _, v in por_categoria), 2)
    total_ant = historico[-2]["total"]  # o mês anterior é sempre o penúltimo da série

    return {
        "mes": mes,
        "ano": ano,
        "mes_nome": _mes_nome(mes, ano),
        "saldo": round(saldo, 2),
        "total_mes": total_mes,
        "total_mes_anterior": total_ant,
        "num_gastos": len(gastos),
        "categorias": [
            {"chave": c, "rotulo": CATEGORIAS.get(c, c), "total": round(v, 2)}
            for c, v in por_categoria
        ],
        "dias": [{"dia": d, "total": round(v, 2)} for d, v in por_dia],
        "historico": historico,
        "gastos": [
            {"id": i, "categoria": c, "rotulo": CATEGORIAS.get(c, c), "valor": round(v, 2),
             "descricao": d or "", "data": dt}
            for i, c, v, d, dt in gastos
        ],
    }


def _deletar(user_id: int, gasto_id: int) -> bool:
    with _get_conn(user_id) as conn:
        row = conn.execute("SELECT valor FROM gastos WHERE id = ?", (gasto_id,)).fetchone()
        if not row:
            return False
        cur = conn.execute("DELETE FROM gastos WHERE id = ?", (gasto_id,))
        if cur.rowcount > 0:
            conn.execute("UPDATE saldo SET valor = valor + ? WHERE id = 1", (row[0],))
            return True
        return False


# ─── Saldo ────────────────────────────────────────────────────────────────────

def _get_saldo(user_id: int) -> float:
    with _get_conn(user_id) as conn:
        row = conn.execute("SELECT valor FROM saldo WHERE id = 1").fetchone()
        return row[0] if row else 0.0


def _add_saldo(user_id: int, valor: float) -> float:
    with _get_conn(user_id) as conn:
        conn.execute("UPDATE saldo SET valor = valor + ? WHERE id = 1", (valor,))
        row = conn.execute("SELECT valor FROM saldo WHERE id = 1").fetchone()
        return row[0]


def _deduct_saldo(user_id: int, valor: float) -> float:
    with _get_conn(user_id) as conn:
        conn.execute("UPDATE saldo SET valor = valor - ? WHERE id = 1", (valor,))
        row = conn.execute("SELECT valor FROM saldo WHERE id = 1").fetchone()
        return row[0]


def _reset_saldo(user_id: int) -> None:
    with _get_conn(user_id) as conn:
        conn.execute("UPDATE saldo SET valor = 0 WHERE id = 1")


# ─── Lista de compras ─────────────────────────────────────────────────────────

def _lista_add(user_id: int, nome: str, valor_unit: float, quantidade: int) -> int:
    subtotal = round(valor_unit * quantidade, 2)
    with _get_conn(user_id) as conn:
        cur = conn.execute(
            "INSERT INTO lista_compras (nome, valor_unit, quantidade, subtotal) VALUES (?, ?, ?, ?)",
            (nome, valor_unit, quantidade, subtotal),
        )
        return cur.lastrowid


def _lista_get(user_id: int) -> list:
    with _get_conn(user_id) as conn:
        return conn.execute(
            "SELECT id, nome, valor_unit, quantidade, subtotal FROM lista_compras ORDER BY id"
        ).fetchall()


def _lista_remove(user_id: int, item_id: int) -> bool:
    with _get_conn(user_id) as conn:
        cur = conn.execute("DELETE FROM lista_compras WHERE id = ?", (item_id,))
        return cur.rowcount > 0


def _lista_clear(user_id: int) -> None:
    with _get_conn(user_id) as conn:
        conn.execute("DELETE FROM lista_compras")


def _lista_total(items: list) -> float:
    return round(sum(row[4] for row in items), 2)


# ─── API do Mini App (escrita) ────────────────────────────────────────────────
# Funções sem Telegram: validam a entrada, rodam numa única transação, fecham a própria
# conexão e devolvem dicts. Entrada inválida vira ErroValidacao (mensagem segura em português).

class ErroValidacao(ValueError):
    """Entrada inválida vinda do Mini App; a mensagem pode ser mostrada ao usuário."""


VALOR_MAX = 10_000_000
LISTA_MAX_ITENS = 200
GASTOS_MAX = 100_000  # teto de lançamentos por usuário (protege o disco com cadastro livre)


def _valor(v, campo: str = "Valor") -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ErroValidacao(f"{campo} inválido.")
    if not math.isfinite(v) or v > VALOR_MAX:
        raise ErroValidacao(f"{campo} inválido ou alto demais.")
    v = round(float(v), 2)
    if v <= 0:
        raise ErroValidacao(f"{campo} deve ser maior que zero.")
    return v


def _texto(v, mensagem_vazio: str, limite: int, obrigatorio: bool = False) -> str:
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ErroValidacao("Texto inválido.")
    v = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", v)).strip()
    if obrigatorio and not v:
        raise ErroValidacao(mensagem_vazio)
    if len(v) > limite:
        raise ErroValidacao(f"Texto muito longo (máximo {limite} caracteres).")
    return v


def _categoria(v) -> str:
    if not isinstance(v, str) or v not in CATEGORIAS:
        raise ErroValidacao("Categoria inválida.")
    return v


def _data(v) -> str:
    """Data do gasto (AAAA-MM-DD). Vazia = hoje; não aceita antes de 2000 nem depois de amanhã."""
    if v in (None, ""):
        return date.today().isoformat()
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        raise ErroValidacao("Data inválida.")
    try:
        d = date.fromisoformat(v)
    except ValueError:
        raise ErroValidacao("Data inválida.")
    if d < date(2000, 1, 1) or d > date.today() + timedelta(days=1):
        raise ErroValidacao("Data fora do intervalo permitido.")
    return d.isoformat()


def _inteiro(v, minimo: int, maximo: int, nome: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not (minimo <= v <= maximo):
        raise ErroValidacao(f"{nome} inválido(a).")
    return v


def _saldo_atual(conn) -> float:
    return round(conn.execute("SELECT valor FROM saldo WHERE id = 1").fetchone()[0], 2)


def _checar_limite_gastos(conn) -> None:
    if conn.execute("SELECT COUNT(*) FROM gastos").fetchone()[0] >= GASTOS_MAX:
        raise ErroValidacao(f"Limite de {GASTOS_MAX} lançamentos atingido. Exclua gastos antigos.")


def lancar_gasto(user_id: int, categoria, valor, descricao="", data=None) -> dict:
    cat, val = _categoria(categoria), _valor(valor)
    desc, dia = _texto(descricao, "", 200), _data(data)
    with closing(_get_conn(user_id)) as conn, conn:
        _checar_limite_gastos(conn)
        cur = conn.execute(
            "INSERT INTO gastos (categoria, valor, descricao, data) VALUES (?, ?, ?, ?)",
            (cat, val, desc, dia),
        )
        conn.execute("UPDATE saldo SET valor = valor - ? WHERE id = 1", (val,))
        return {"id": cur.lastrowid, "saldo": _saldo_atual(conn)}


def excluir_gasto(user_id: int, gasto_id) -> dict:
    gid = _inteiro(gasto_id, 1, 2 ** 53, "Gasto")
    with closing(_get_conn(user_id)) as conn, conn:
        row = conn.execute("SELECT valor FROM gastos WHERE id = ?", (gid,)).fetchone()
        if not row:
            raise ErroValidacao("Gasto não encontrado.")
        conn.execute("DELETE FROM gastos WHERE id = ?", (gid,))
        conn.execute("UPDATE saldo SET valor = valor + ? WHERE id = 1", (row[0],))
        return {"saldo": _saldo_atual(conn)}


def adicionar_saldo(user_id: int, valor) -> dict:
    val = _valor(valor)
    with closing(_get_conn(user_id)) as conn, conn:
        conn.execute("UPDATE saldo SET valor = valor + ? WHERE id = 1", (val,))
        return {"saldo": _saldo_atual(conn)}


def zerar_saldo(user_id: int) -> dict:
    with closing(_get_conn(user_id)) as conn, conn:
        conn.execute("UPDATE saldo SET valor = 0 WHERE id = 1")
        return {"saldo": 0.0}


def saldo_obter(user_id: int) -> float:
    with closing(_get_conn(user_id)) as conn:
        return _saldo_atual(conn)


def lista_obter(user_id: int) -> dict:
    with closing(_get_conn(user_id)) as conn:
        rows = conn.execute(
            "SELECT id, nome, valor_unit, quantidade, subtotal FROM lista_compras ORDER BY id"
        ).fetchall()
        saldo = _saldo_atual(conn)
    itens = [
        {"id": i, "nome": n, "valor_unit": round(v, 2), "quantidade": q, "subtotal": round(s, 2)}
        for i, n, v, q, s in rows
    ]
    return {"itens": itens, "total": round(sum(x["subtotal"] for x in itens), 2), "saldo": saldo}


def lista_adicionar(user_id: int, nome, valor_unit, quantidade=1) -> dict:
    nome = _texto(nome, "Informe o nome do item.", 80, obrigatorio=True)
    vu = _valor(valor_unit, "Valor")
    qtd = _inteiro(quantidade, 1, 999, "Quantidade")
    with closing(_get_conn(user_id)) as conn, conn:
        if conn.execute("SELECT COUNT(*) FROM lista_compras").fetchone()[0] >= LISTA_MAX_ITENS:
            raise ErroValidacao(f"A lista já tem o máximo de {LISTA_MAX_ITENS} itens.")
        conn.execute(
            "INSERT INTO lista_compras (nome, valor_unit, quantidade, subtotal) VALUES (?, ?, ?, ?)",
            (nome, vu, qtd, round(vu * qtd, 2)),
        )
    return lista_obter(user_id)


def lista_adicionar_lote(user_id: int, itens) -> dict:
    """Adiciona vários itens de uma vez (leitura de cupom fiscal). Tudo ou nada: valida todos antes de gravar."""
    if not isinstance(itens, list) or not itens:
        raise ErroValidacao("Nenhum item para adicionar.")
    if len(itens) > LISTA_MAX_ITENS:
        raise ErroValidacao(f"Envie no máximo {LISTA_MAX_ITENS} itens por vez.")
    limpos = []
    for it in itens:
        if not isinstance(it, dict):
            raise ErroValidacao("Item inválido.")
        nome = _texto(it.get("nome"), "Informe o nome do item.", 80, obrigatorio=True)
        vu = _valor(it.get("valor_unit"), "Valor")
        qtd = _inteiro(it.get("quantidade", 1), 1, 999, "Quantidade")
        limpos.append((nome, vu, qtd, round(vu * qtd, 2)))
    with closing(_get_conn(user_id)) as conn, conn:
        atual = conn.execute("SELECT COUNT(*) FROM lista_compras").fetchone()[0]
        if atual + len(limpos) > LISTA_MAX_ITENS:
            raise ErroValidacao(f"A lista passaria do máximo de {LISTA_MAX_ITENS} itens.")
        conn.executemany(
            "INSERT INTO lista_compras (nome, valor_unit, quantidade, subtotal) VALUES (?, ?, ?, ?)", limpos,
        )
    return lista_obter(user_id)


def lista_remover(user_id: int, item_id) -> dict:
    iid = _inteiro(item_id, 1, 2 ** 53, "Item")
    with closing(_get_conn(user_id)) as conn, conn:
        if conn.execute("DELETE FROM lista_compras WHERE id = ?", (iid,)).rowcount == 0:
            raise ErroValidacao("Item não encontrado.")
    return lista_obter(user_id)


def lista_limpar(user_id: int) -> dict:
    with closing(_get_conn(user_id)) as conn, conn:
        conn.execute("DELETE FROM lista_compras")
    return lista_obter(user_id)


def lista_finalizar(user_id: int, categoria, abater, salvar) -> dict:
    """Fecha a compra: opcionalmente abate do saldo e/ou salva no histórico; sempre esvazia a lista."""
    cat = _categoria(categoria)
    if not isinstance(abater, bool) or not isinstance(salvar, bool):
        raise ErroValidacao("Opções inválidas.")
    with closing(_get_conn(user_id)) as conn, conn:
        itens = conn.execute("SELECT nome, subtotal FROM lista_compras ORDER BY id").fetchall()
        if not itens:
            raise ErroValidacao("A lista está vazia.")
        total = round(sum(s for _, s in itens), 2)
        if salvar:
            _checar_limite_gastos(conn)
        if abater:
            conn.execute("UPDATE saldo SET valor = valor - ? WHERE id = 1", (total,))
        if salvar:
            nomes = ", ".join(n for n, _ in itens)
            conn.execute(
                "INSERT INTO gastos (categoria, valor, descricao, data) VALUES (?, ?, ?, ?)",
                (cat, total, f"Lista: {nomes}"[:200], date.today().isoformat()),
            )
        conn.execute("DELETE FROM lista_compras")
        return {"total": total, "saldo": _saldo_atual(conn), "abatido": abater, "salvo": salvar}


# ─── Visual helpers ───────────────────────────────────────────────────────────
# Leitura de etiqueta/cupom por foto é feita por IA de visão em leitor.py, chamada
# direto pelo Mini App (webapp.py) — não há mais fluxo de carteira por texto no chat.

def _mes_nome(mes: int, ano: int) -> str:
    return f"{MESES_PT[mes]}/{ano}"


def _fmt(v: float) -> str:
    """Formata valor em reais no padrão brasileiro: R$ 1.234,56"""
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

