"""
Carteira de gastos — um banco SQLite por usuário em gastos/<user_id>.db
"""
import math
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from telegram.ext import ContextTypes

from config import WEBAPP_URL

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


# ─── OCR ─────────────────────────────────────────────────────────────────────

# A leitura de etiqueta por foto é feita por IA de visão em leitor.py (o EasyOCR/PyTorch foi removido).

def _parse_item_text(text: str) -> tuple:
    """Extrai (nome, valor) de 'feijão 13' ou 'arroz R$ 8,50'."""
    text = text.strip()

    # Prioridade 1: R$ explícito
    match = re.search(r'R\$\s*(\d+(?:[.,]\d{1,2})?)', text)

    # Prioridade 2: número com exatamente 2 casas decimais
    if not match:
        match = re.search(r'(?<!\d)(\d+[.,]\d{2})(?!\d)', text)

    # Prioridade 3: último número do texto
    if not match:
        all_matches = list(re.finditer(r'(?<!\d)(\d+(?:[.,]\d{1,2})?)(?!\d)', text))
        match = all_matches[-1] if all_matches else None

    if not match:
        return None, None

    try:
        valor = float(match.group(1).replace(',', '.'))
        if valor <= 0:
            raise ValueError
    except ValueError:
        return None, None

    nome = text[:match.start()].strip()
    nome = re.sub(r'\s+', ' ', nome).strip()
    return (nome or None), valor


# ─── Visual helpers ───────────────────────────────────────────────────────────

def _mes_nome(mes: int, ano: int) -> str:
    return f"{MESES_PT[mes]}/{ano}"


def _barra(pct: float, largura: int = 10) -> str:
    preenchido = round(pct / 100 * largura)
    return "█" * preenchido + "░" * (largura - preenchido)


def _fmt(v: float) -> str:
    """Formata valor em reais no padrão brasileiro: R$ 1.234,56"""
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _esc(text: str) -> str:
    """Escapa caracteres especiais do Markdown v1."""
    for ch in ("*", "_", "`", "["):
        text = text.replace(ch, f"\\{ch}")
    return text


# ─── Teclados ─────────────────────────────────────────────────────────────────

def _kbd_wallet() -> InlineKeyboardMarkup:
    linhas = [
        [
            InlineKeyboardButton("➕ Lançar Gasto", callback_data="wallet_lancar"),
            InlineKeyboardButton("💳 Saldo",        callback_data="wallet_saldo"),
        ],
        [InlineKeyboardButton("🛒 Lista de Compras", callback_data="wallet_lista")],
        [
            InlineKeyboardButton("📋 Ver Gastos",    callback_data="wallet_ver"),
            InlineKeyboardButton("📊 Resumo do Mês", callback_data="wallet_resumo"),
        ],
    ]
    # Botão do Mini App só aparece se o endereço HTTPS estiver configurado
    if WEBAPP_URL:
        linhas.append([InlineKeyboardButton("📱 Abrir Carteira (app)", web_app=WebAppInfo(url=WEBAPP_URL))])
    linhas.append([InlineKeyboardButton("◀️ Voltar", callback_data="voltar")])
    return InlineKeyboardMarkup(linhas)


def _kbd_categorias() -> InlineKeyboardMarkup:
    items = list(CATEGORIAS.items())
    rows = [
        [InlineKeyboardButton(label, callback_data=f"wallet_cat_{key}")
         for key, label in items[i:i + 2]]
        for i in range(0, len(items), 2)
    ]
    rows.append([InlineKeyboardButton("❌ Cancelar", callback_data="carteira")])
    return InlineKeyboardMarkup(rows)


def _back_kbd() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Voltar", callback_data="carteira")]])


def _kbd_saldo() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Adicionar Saldo", callback_data="wallet_saldo_add")],
        [InlineKeyboardButton("🔄 Resetar Saldo",   callback_data="wallet_saldo_reset")],
        [InlineKeyboardButton("◀️ Voltar",          callback_data="carteira")],
    ])


def _kbd_confirmar_reset() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Sim, zerar",  callback_data="wallet_saldo_reset_sim"),
            InlineKeyboardButton("❌ Cancelar",    callback_data="wallet_saldo"),
        ],
    ])


def _kbd_lista_vazia() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✏️ Texto", callback_data="wallet_lista_add_texto"),
            InlineKeyboardButton("📷 Foto",  callback_data="wallet_lista_add_foto"),
        ],
        [InlineKeyboardButton("🧾 Cupom fiscal", callback_data="wallet_lista_add_recibo")],
        [InlineKeyboardButton("◀️ Voltar", callback_data="carteira")],
    ])


def _kbd_lista_com_itens() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✏️ Texto", callback_data="wallet_lista_add_texto"),
            InlineKeyboardButton("📷 Foto",  callback_data="wallet_lista_add_foto"),
        ],
        [InlineKeyboardButton("🧾 Cupom fiscal", callback_data="wallet_lista_add_recibo")],
        [
            InlineKeyboardButton("🗑️ Remover item", callback_data="wallet_lista_remover"),
            InlineKeyboardButton("✅ Finalizar",     callback_data="wallet_lista_finalizar"),
        ],
        [InlineKeyboardButton("◀️ Voltar", callback_data="carteira")],
    ])


def _kbd_lista_mais() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➕ Mais itens", callback_data="wallet_lista"),
            InlineKeyboardButton("✅ Finalizar",  callback_data="wallet_lista_finalizar"),
        ],
    ])


def _kbd_confirmar_ocr() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Confirmar", callback_data="wallet_lista_confirma"),
            InlineKeyboardButton("✏️ Corrigir",  callback_data="wallet_lista_corrige"),
        ],
        [InlineKeyboardButton("❌ Cancelar", callback_data="wallet_lista")],
    ])


def _kbd_confirmar_recibo() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Adicionar tudo", callback_data="wallet_recibo_confirma")],
        [InlineKeyboardButton("❌ Cancelar", callback_data="wallet_lista")],
    ])


def _kbd_abater() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💰 Sim, abater", callback_data="wallet_lista_abater_sim"),
            InlineKeyboardButton("❌ Não",         callback_data="wallet_lista_abater_nao"),
        ],
    ])


def _kbd_pos_abater() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💾 Salvar no histórico", callback_data="wallet_lista_salvar"),
            InlineKeyboardButton("🗑️ Apagar lista",        callback_data="wallet_lista_apagar"),
        ],
    ])


# ─── Renderers ────────────────────────────────────────────────────────────────

def _render_gastos(rows: list, mes: int, ano: int) -> tuple:
    """Retorna (text, InlineKeyboardMarkup) para a lista de gastos do mês."""
    nome = _mes_nome(mes, ano)
    linhas = [f"📋 *Gastos de {nome}*", "━━━━━━━━━━━━━━━━━━", ""]
    kbd_rows = []
    total = 0.0

    for row_id, cat, valor, desc, data_str in rows:
        emoji = CATEGORIAS.get(cat, "📦 Outros").split()[0]
        cat_nome = CATEGORIAS.get(cat, cat).split(" ", 1)[1]
        dia = data_str[8:10] + "/" + data_str[5:7]
        desc_txt = f" · _{_esc(desc)}_" if desc else ""
        linhas.append(f"{emoji} *{_fmt(valor)}* · {cat_nome}{desc_txt} · {dia}")
        kbd_rows.append([InlineKeyboardButton(
            f"🗑️ #{row_id} {cat_nome} {_fmt(valor)}",
            callback_data=f"wallet_del_{row_id}",
        )])
        total += valor

    linhas += ["", f"💰 *Total: {_fmt(total)}*"]
    kbd_rows.append([InlineKeyboardButton("◀️ Voltar", callback_data="carteira")])
    return "\n".join(linhas), InlineKeyboardMarkup(kbd_rows)


def _render_resumo(rows: list, mes: int, ano: int) -> str:
    """Retorna texto do resumo mensal com gráfico de barras."""
    nome = _mes_nome(mes, ano)
    total = sum(v for _, v in rows)
    linhas = [f"📊 *Resumo de {nome}*", "━━━━━━━━━━━━━━━━━━", ""]

    for cat, soma in rows:
        label = CATEGORIAS.get(cat, cat)
        pct = (soma / total * 100) if total else 0
        barra = _barra(pct)
        linhas.append(f"{label}")
        linhas.append(f"`{barra}` {pct:.0f}% — {_fmt(soma)}")
        linhas.append("")

    linhas.append(f"💰 *Total: {_fmt(total)}*")
    return "\n".join(linhas)


def _render_lista(items: list, titulo: str = "🛒 *Lista de Compras*") -> str:
    total = _lista_total(items)
    linhas = [titulo, "━━━━━━━━━━━━━━━━━━", ""]
    for _, nome, valor_unit, qtd, subtotal in items:
        if qtd > 1:
            linhas.append(
                f"• *{_esc(nome)}* x{qtd} ({_fmt(valor_unit)} un.) = *{_fmt(subtotal)}*"
            )
        else:
            linhas.append(f"• *{_esc(nome)}* — *{_fmt(subtotal)}*")
    linhas += ["", f"💰 *Total: {_fmt(total)}*"]
    return "\n".join(linhas)


# ─── Handlers ─────────────────────────────────────────────────────────────────

async def show_wallet_menu(query) -> None:
    user_id = query.from_user.id
    now = datetime.now()
    saldo = _get_saldo(user_id)
    rows = _resumo(user_id, now.month, now.year)
    gasto_mes = sum(v for _, v in rows)

    # O saldo já é abatido a cada gasto lançado; subtrair o gasto do mês de novo
    # contaria o mesmo valor duas vezes.
    text = (
        "💰 *Carteira de Gastos*\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"💳 Saldo atual: *{_fmt(saldo)}*\n"
        f"📉 Gasto em {MESES_PT[now.month]}: *{_fmt(gasto_mes)}*"
    )
    await query.edit_message_text(text, reply_markup=_kbd_wallet(), parse_mode="Markdown")


async def handle_wallet_callback(query, context: ContextTypes.DEFAULT_TYPE) -> None:
    data = query.data
    user_id = query.from_user.id

    if data == "carteira":
        await show_wallet_menu(query)

    elif data == "wallet_lancar":
        await query.edit_message_text(
            "📂 *Selecione a categoria:*",
            reply_markup=_kbd_categorias(),
            parse_mode="Markdown",
        )

    elif data.startswith("wallet_cat_"):
        cat_key = data[len("wallet_cat_"):]
        if cat_key not in CATEGORIAS:
            await query.answer("Categoria inválida.")
            return
        context.user_data["wallet_categoria"] = cat_key
        context.user_data["awaiting_command"] = "wallet_valor"
        await query.edit_message_text(
            f"Categoria: {CATEGORIAS[cat_key]}\n\n💵 *Digite o valor:*\n_(ex: 29.90 ou 29,90)_",
            parse_mode="Markdown",
        )

    elif data == "wallet_ver":
        now = datetime.now()
        rows = _listar(user_id, now.month, now.year)
        if not rows:
            await query.edit_message_text(
                f"📋 Nenhum gasto em {_mes_nome(now.month, now.year)}.",
                reply_markup=_back_kbd(),
            )
            return
        text, kbd = _render_gastos(rows, now.month, now.year)
        await query.edit_message_text(text, reply_markup=kbd, parse_mode="Markdown")

    elif data == "wallet_resumo":
        now = datetime.now()
        rows = _resumo(user_id, now.month, now.year)
        if not rows:
            await query.edit_message_text(
                f"📊 Nenhum gasto em {_mes_nome(now.month, now.year)}.",
                reply_markup=_back_kbd(),
            )
            return
        text = _render_resumo(rows, now.month, now.year)
        await query.edit_message_text(text, reply_markup=_back_kbd(), parse_mode="Markdown")

    elif data.startswith("wallet_del_"):
        try:
            gasto_id = int(data[len("wallet_del_"):])
        except ValueError:
            await query.answer("ID inválido.")
            return
        ok = _deletar(user_id, gasto_id)
        await query.answer("✅ Deletado!" if ok else "Gasto não encontrado.")
        now = datetime.now()
        rows = _listar(user_id, now.month, now.year)
        if not rows:
            await query.edit_message_text(
                f"📋 Nenhum gasto em {_mes_nome(now.month, now.year)}.",
                reply_markup=_back_kbd(),
            )
            return
        text, kbd = _render_gastos(rows, now.month, now.year)
        await query.edit_message_text(text, reply_markup=kbd, parse_mode="Markdown")

    # ── Saldo ──────────────────────────────────────────────────────────────────

    elif data == "wallet_saldo":
        saldo = _get_saldo(user_id)
        now = datetime.now()
        rows = _resumo(user_id, now.month, now.year)
        gasto_mes = sum(v for _, v in rows)
        text = (
            "💳 *Saldo*\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🏦 Saldo atual: *{_fmt(saldo)}*\n"
            f"📉 Gasto em {MESES_PT[now.month]}: *{_fmt(gasto_mes)}*"
        )
        await query.edit_message_text(text, reply_markup=_kbd_saldo(), parse_mode="Markdown")

    elif data == "wallet_saldo_add":
        context.user_data["awaiting_command"] = "wallet_saldo_valor"
        await query.edit_message_text(
            "💵 *Digite o valor a adicionar ao saldo:*\n_(ex: 500 ou 1500,00)_",
            parse_mode="Markdown",
        )

    elif data == "wallet_saldo_reset":
        saldo = _get_saldo(user_id)
        await query.edit_message_text(
            f"⚠️ *Resetar saldo?*\n\nSaldo atual: *{_fmt(saldo)}*\n\nEssa ação zerará o saldo. Confirma?",
            reply_markup=_kbd_confirmar_reset(),
            parse_mode="Markdown",
        )

    elif data == "wallet_saldo_reset_sim":
        _reset_saldo(user_id)
        await query.edit_message_text(
            "✅ *Saldo zerado com sucesso.*",
            reply_markup=_kbd_saldo(),
            parse_mode="Markdown",
        )

    # ── Lista de compras ───────────────────────────────────────────────────────

    elif data == "wallet_lista":
        items = _lista_get(user_id)
        if not items:
            await query.edit_message_text(
                "🛒 *Lista de Compras*\n\nLista vazia. Adicione o primeiro item:",
                reply_markup=_kbd_lista_vazia(),
                parse_mode="Markdown",
            )
        else:
            text = _render_lista(items)
            await query.edit_message_text(text, reply_markup=_kbd_lista_com_itens(), parse_mode="Markdown")

    elif data == "wallet_lista_add_texto":
        context.user_data["awaiting_command"] = "wallet_lista_item"
        await query.edit_message_text(
            "✏️ *Digite o item e o valor:*\n_(ex: feijão 13 ou arroz 8,50)_",
            parse_mode="Markdown",
        )

    elif data == "wallet_lista_add_foto":
        context.user_data["awaiting_command"] = "wallet_lista_foto"
        await query.edit_message_text(
            "📷 *Envie a foto do item ou da etiqueta de preço:*\n"
            "_(a IA lê o nome e o preço; você confere antes de adicionar)_",
            parse_mode="Markdown",
        )

    elif data == "wallet_lista_add_recibo":
        context.user_data["awaiting_command"] = "wallet_lista_recibo_foto"
        await query.edit_message_text(
            "🧾 *Envie a foto do cupom fiscal completo:*\n"
            "_(a IA lê todos os itens; você confere antes de adicionar)_",
            parse_mode="Markdown",
        )

    elif data == "wallet_recibo_confirma":
        itens = context.user_data.pop("wallet_recibo_itens", None)
        if not itens:
            await query.answer("Dados do cupom não encontrados. Tente novamente.")
            return
        try:
            lista_adicionar_lote(user_id, [
                {"nome": it["nome"], "valor_unit": it["valor"], "quantidade": 1} for it in itens
            ])
        except ErroValidacao as e:
            await query.edit_message_text(f"❌ {_esc(str(e))}", reply_markup=_kbd_lista_com_itens())
            return
        items = _lista_get(user_id)
        await query.edit_message_text(_render_lista(items), reply_markup=_kbd_lista_mais(), parse_mode="Markdown")

    elif data == "wallet_lista_confirma":
        nome = context.user_data.get("wallet_ocr_nome")
        valor = context.user_data.get("wallet_ocr_valor")
        if not nome or not valor:
            await query.answer("Dados da leitura não encontrados. Tente novamente.")
            return
        context.user_data["wallet_lista_nome_tmp"] = nome
        context.user_data["wallet_lista_valor_tmp"] = valor
        context.user_data["awaiting_command"] = "wallet_lista_qtd"
        await query.edit_message_text(
            f"✅ *{_esc(nome)}* — {_fmt(valor)}\n\n🔢 *Quantos?* _(ex: 1)_",
            parse_mode="Markdown",
        )

    elif data == "wallet_lista_corrige":
        context.user_data["awaiting_command"] = "wallet_lista_item"
        await query.edit_message_text(
            "✏️ *Digite o item e o valor corretos:*\n_(ex: feijão 13 ou arroz 8,50)_",
            parse_mode="Markdown",
        )

    elif data == "wallet_lista_remover":
        items = _lista_get(user_id)
        if not items:
            await query.answer("Lista vazia.")
            return
        total = _lista_total(items)
        kbd_rows = [
            [InlineKeyboardButton(
                f"🗑️ {row[1]} x{row[3]} = {_fmt(row[4])}",
                callback_data=f"wallet_lista_rem_{row[0]}",
            )]
            for row in items
        ]
        kbd_rows.append([InlineKeyboardButton("◀️ Voltar", callback_data="wallet_lista")])
        await query.edit_message_text(
            f"🗑️ *Remover item*\nTotal atual: *{_fmt(total)}*\n\nToque no item para remover:",
            reply_markup=InlineKeyboardMarkup(kbd_rows),
            parse_mode="Markdown",
        )

    elif data.startswith("wallet_lista_rem_"):
        try:
            item_id = int(data[len("wallet_lista_rem_"):])
        except ValueError:
            await query.answer("ID inválido.")
            return
        ok = _lista_remove(user_id, item_id)
        await query.answer("✅ Removido!" if ok else "Item não encontrado.")
        items = _lista_get(user_id)
        if not items:
            await query.edit_message_text(
                "🛒 *Lista de Compras*\n\nLista vazia. Adicione o primeiro item:",
                reply_markup=_kbd_lista_vazia(),
                parse_mode="Markdown",
            )
            return
        total = _lista_total(items)
        kbd_rows = [
            [InlineKeyboardButton(
                f"🗑️ {row[1]} x{row[3]} = {_fmt(row[4])}",
                callback_data=f"wallet_lista_rem_{row[0]}",
            )]
            for row in items
        ]
        kbd_rows.append([InlineKeyboardButton("◀️ Voltar", callback_data="wallet_lista")])
        await query.edit_message_text(
            f"🗑️ *Remover item*\nTotal atual: *{_fmt(total)}*\n\nToque no item para remover:",
            reply_markup=InlineKeyboardMarkup(kbd_rows),
            parse_mode="Markdown",
        )

    elif data == "wallet_lista_finalizar":
        items = _lista_get(user_id)
        if not items:
            await query.answer("Lista vazia.")
            return
        total = _lista_total(items)
        context.user_data["wallet_lista_total"] = total
        # Escolher categoria antes de abater
        cat_label = CATEGORIAS.get(context.user_data.get("wallet_lista_cat", "alimentacao"), "🍔 Alimentação")
        text = _render_lista(items, f"🛒 *Lista Finalizada — {cat_label}*")
        text += "\n\n📂 *Categoria da lista:*"
        kbd_rows = [
            [InlineKeyboardButton(label, callback_data=f"wallet_lista_cat_{key}")]
            for key, label in CATEGORIAS.items()
        ]
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kbd_rows), parse_mode="Markdown")

    elif data.startswith("wallet_lista_cat_"):
        cat_key = data[len("wallet_lista_cat_"):]
        if cat_key not in CATEGORIAS:
            await query.answer("Categoria inválida.")
            return
        context.user_data["wallet_lista_cat"] = cat_key
        items = _lista_get(user_id)
        total = context.user_data.get("wallet_lista_total", _lista_total(items))
        saldo = _get_saldo(user_id)
        cat_label = CATEGORIAS[cat_key]
        text = _render_lista(items, f"🛒 *Lista Finalizada — {cat_label}*")
        text += f"\n\n💳 Saldo atual: *{_fmt(saldo)}*\n\n💰 *Deseja abater do saldo?*"
        await query.edit_message_text(text, reply_markup=_kbd_abater(), parse_mode="Markdown")

    elif data == "wallet_lista_abater_sim":
        total = context.user_data.get("wallet_lista_total", 0.0)
        novo_saldo = _deduct_saldo(user_id, total)
        await query.edit_message_text(
            f"✅ *{_fmt(total)} abatido do saldo.*\n"
            f"💳 Novo saldo: *{_fmt(novo_saldo)}*\n\n"
            "O que deseja fazer com a lista?",
            reply_markup=_kbd_pos_abater(),
            parse_mode="Markdown",
        )

    elif data == "wallet_lista_abater_nao":
        await query.edit_message_text(
            "Ok! O que deseja fazer com a lista?",
            reply_markup=_kbd_pos_abater(),
            parse_mode="Markdown",
        )

    elif data == "wallet_lista_salvar":
        items = _lista_get(user_id)
        total = context.user_data.get("wallet_lista_total", _lista_total(items))
        cat_key = context.user_data.pop("wallet_lista_cat", "alimentacao")
        cat_label = CATEGORIAS.get(cat_key, "📦 Outros")
        if items:
            nomes = ", ".join(row[1] for row in items)
            _lancar(user_id, cat_key, total, f"Lista: {nomes}"[:200])
        _lista_clear(user_id)
        await query.edit_message_text(
            f"✅ *Lista salva no histórico!*\n💰 *{_fmt(total)}* em {cat_label}",
            reply_markup=_back_kbd(),
            parse_mode="Markdown",
        )

    elif data == "wallet_lista_apagar":
        _lista_clear(user_id)
        await query.edit_message_text(
            "🗑️ Lista apagada.",
            reply_markup=_back_kbd(),
            parse_mode="Markdown",
        )


async def handle_wallet_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Retorna True se o input foi consumido pela wallet (interrompe o handler geral)."""
    awaiting = context.user_data.get("awaiting_command")

    if awaiting == "wallet_valor":
        text = update.message.text.strip().replace(",", ".")
        try:
            valor = float(text)
            if valor <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("❌ Valor inválido. Digite um número positivo (ex: 29.90):")
            return True
        context.user_data["wallet_valor"] = valor
        context.user_data["awaiting_command"] = "wallet_descricao"
        cat = CATEGORIAS[context.user_data["wallet_categoria"]]
        await update.message.reply_text(
            f"Categoria: {cat} | {_fmt(valor)}\n\n📝 *Descrição:*\n_(ou envie `-` para pular)_",
            parse_mode="Markdown",
        )
        return True

    elif awaiting == "wallet_descricao":
        desc = update.message.text.strip()
        if desc == "-":
            desc = ""
        user_id = update.effective_user.id
        cat = context.user_data.get("wallet_categoria", "outros")
        valor = context.user_data.get("wallet_valor", 0.0)
        _lancar(user_id, cat, valor, desc)
        novo_saldo = _deduct_saldo(user_id, valor)
        context.user_data["awaiting_command"] = None
        label = CATEGORIAS.get(cat, cat)
        await update.message.reply_text(
            f"✅ *Gasto registrado!*\n\n{label} — {_fmt(valor)}"
            + (f"\n📝 _{_esc(desc)}_" if desc else "")
            + f"\n\n💳 Saldo restante: *{_fmt(novo_saldo)}*",
            reply_markup=_kbd_wallet(),
            parse_mode="Markdown",
        )
        return True

    elif awaiting == "wallet_saldo_valor":
        text = update.message.text.strip().replace(",", ".")
        try:
            valor = float(text)
            if valor <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("❌ Valor inválido. Digite um número positivo (ex: 500):")
            return True
        user_id = update.effective_user.id
        novo_saldo = _add_saldo(user_id, valor)
        context.user_data["awaiting_command"] = None
        await update.message.reply_text(
            f"✅ *{_fmt(valor)} adicionado ao saldo!*\n💳 Saldo atual: *{_fmt(novo_saldo)}*",
            reply_markup=_kbd_wallet(),
            parse_mode="Markdown",
        )
        return True

    elif awaiting == "wallet_lista_item":
        text = update.message.text.strip()
        nome, valor = _parse_item_text(text)
        if nome is None or valor is None:
            await update.message.reply_text(
                "❌ Formato inválido. Use: *nome valor*\n_(ex: feijão 13 ou arroz 8,50)_",
                parse_mode="Markdown",
            )
            return True
        context.user_data["wallet_lista_nome_tmp"] = nome
        context.user_data["wallet_lista_valor_tmp"] = valor
        context.user_data["awaiting_command"] = "wallet_lista_qtd"
        await update.message.reply_text(
            f"📦 *{_esc(nome)}* — {_fmt(valor)}\n\n🔢 *Quantos?* _(ex: 1)_",
            parse_mode="Markdown",
        )
        return True

    elif awaiting == "wallet_lista_qtd":
        text = update.message.text.strip()
        try:
            qtd = int(text)
            if qtd <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("❌ Quantidade inválida. Digite um número inteiro positivo (ex: 2):")
            return True
        user_id = update.effective_user.id
        nome = context.user_data.pop("wallet_lista_nome_tmp", "Item")
        valor = context.user_data.pop("wallet_lista_valor_tmp", 0.0)
        context.user_data.pop("wallet_ocr_nome", None)
        context.user_data.pop("wallet_ocr_valor", None)
        _lista_add(user_id, nome, valor, qtd)
        subtotal = round(valor * qtd, 2)
        context.user_data["awaiting_command"] = None
        items = _lista_get(user_id)
        total = _lista_total(items)
        await update.message.reply_text(
            f"✅ *Adicionado!*\n"
            f"📦 *{_esc(nome)}* x{qtd} = *{_fmt(subtotal)}*\n"
            f"🛒 Total da lista: *{_fmt(total)}*",
            reply_markup=_kbd_lista_mais(),
            parse_mode="Markdown",
        )
        return True

    return False


async def handle_wallet_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Despacha a foto recebida conforme o que está sendo aguardado. Retorna True se consumiu."""
    awaiting = context.user_data.get("awaiting_command")
    if awaiting == "wallet_lista_foto":
        return await _handle_foto_etiqueta(update, context)
    if awaiting == "wallet_lista_recibo_foto":
        return await _handle_foto_recibo(update, context)
    return False


async def _handle_foto_etiqueta(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Lê uma foto de etiqueta/item único (awaiting_command == 'wallet_lista_foto')."""
    import leitor  # import tardio: o leitor importa este módulo

    async def manual(texto: str) -> bool:
        await msg.edit_text(f"{texto}\n\nDigite manualmente: *nome valor*", parse_mode="Markdown")
        context.user_data["awaiting_command"] = "wallet_lista_item"
        return True

    msg = await update.message.reply_text("🔍 Lendo a etiqueta com IA...")
    try:
        photo_file = await update.message.photo[-1].get_file()
        bruto = bytes(await photo_file.download_as_bytearray())
        r = await leitor.ler_etiqueta_async(update.effective_user.id, bruto)
    except leitor.ErroLeitura as e:
        return await manual(f"⚠️ {_esc(str(e))}")
    except Exception:
        return await manual("❌ Não consegui processar a imagem.")

    nome, valor = r["nome"], r["valor"]
    if nome is None or valor is None:
        return await manual(f"⚠️ A IA não leu {'o preço' if valor is None else 'o nome'} com segurança.")

    context.user_data["wallet_ocr_nome"] = nome
    context.user_data["wallet_ocr_valor"] = valor
    context.user_data["awaiting_command"] = None
    aviso_kg = "\n⚖️ _Preço por kg: ajuste o valor se for pesar._" if r["por_kg"] else ""
    await msg.edit_text(
        f"📷 *A IA leu:*\n\n"
        f"📦 Nome: *{_esc(nome)}*\n"
        f"💵 Valor: *{_fmt(valor)}*{aviso_kg}\n\n"
        "Está correto?",
        reply_markup=_kbd_confirmar_ocr(),
        parse_mode="Markdown",
    )
    return True


async def _handle_foto_recibo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Lê a foto de um cupom fiscal inteiro (awaiting_command == 'wallet_lista_recibo_foto')."""
    import leitor  # import tardio: o leitor importa este módulo

    msg = await update.message.reply_text("🔍 Lendo o cupom com IA...")
    try:
        photo_file = await update.message.photo[-1].get_file()
        bruto = bytes(await photo_file.download_as_bytearray())
        r = await leitor.ler_recibo_async(update.effective_user.id, bruto)
    except leitor.ErroLeitura as e:
        context.user_data["awaiting_command"] = None
        await msg.edit_text(f"⚠️ {_esc(str(e))}", reply_markup=_kbd_lista_com_itens())
        return True
    except Exception:
        context.user_data["awaiting_command"] = None
        await msg.edit_text("❌ Não consegui processar a imagem do cupom.", reply_markup=_kbd_lista_com_itens())
        return True

    itens = r["itens"]
    context.user_data["wallet_recibo_itens"] = itens
    context.user_data["awaiting_command"] = None
    total = round(sum(it["valor"] for it in itens), 2)
    linhas = [f"🧾 *Encontrei {len(itens)} item(ns):*", ""]
    linhas += [
        f"• {_esc(it['nome'])} — {_fmt(it['valor'])}" + (" (por kg)" if it["por_kg"] else "")
        for it in itens
    ]
    linhas += ["", f"💰 *Total: {_fmt(total)}*", "", "Adicionar todos à lista (1 un. cada)?"]
    await msg.edit_text("\n".join(linhas), reply_markup=_kbd_confirmar_recibo(), parse_mode="Markdown")
    return True
