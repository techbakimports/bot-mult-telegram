"""Investimentos dos usuários comuns: a aba "Investimentos" guardada só no bot.

O administrador continua com a aba ligada à planilha do OneDrive (onedrive.py, lancamentos.py,
historico.py). Aqui cada pessoa tem o próprio banco SQLite em investimentos/<user_id>.db (pasta
separada de gastos/), com uma lista de movimentos (compra, venda, dividendo) que ela mesma lança
e exclui. A carteira, o histórico e os resultados saem dessa lista, a preço de custo (sem
cotação em tempo real), no mesmo formato que a planilha entrega para a tela.

Contas (as mesmas da planilha): preço médio ponderado; a venda sai pelo preço médio; nos EUA o
custo em reais usa o dólar de cada compra e o resultado em reais compara a venda, pelo dólar do
dia, com o custo pelo dólar médio.

Funções síncronas (SQLite e HTTP bloqueantes): o webapp chama dentro de um executor.
"""
import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import historico
import lancamentos as lanc
import wallet

logger = logging.getLogger(__name__)

DIR = Path("investimentos")
MAX_MOVIMENTOS = 5000        # por pessoa: o servidor é pequeno
SOBRA_QTD = historico._SOBRA_QTD   # resto de arredondamento que ainda conta como posição zerada
CLASSES_BR = ("FII", "AÇÃO", "ETF", "BDR")

# tipo que a tela manda -> (tipo do movimento, mercado)
TIPOS = {
    "compra_eua": ("compra", "EUA"), "compra_br": ("compra", "BR"),
    "venda_eua": ("venda", "EUA"), "venda_br": ("venda", "BR"),
    "dividendo_eua": ("dividendo", "EUA"), "dividendo_br": ("dividendo", "BR"),
}
_NOME_MERCADO = {"EUA": "EUA", "BR": "Brasil"}
_ROTULO_TIPO = {"compra": "Compra", "venda": "Venda", "dividendo": "Dividendo"}


# ─── Banco ────────────────────────────────────────────────────────────────────

def _caminho(user_id: int) -> Path:
    return DIR / f"{int(user_id)}.db"


def _conn(user_id: int) -> sqlite3.Connection:
    DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(_caminho(user_id))
    conn.execute("PRAGMA journal_mode=WAL")
    # dividendo: `total` guarda o valor recebido e `imposto` o que foi retido
    conn.execute("""
        CREATE TABLE IF NOT EXISTS movimentos (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            tipo      TEXT NOT NULL CHECK (tipo IN ('compra', 'venda', 'dividendo')),
            mercado   TEXT NOT NULL CHECK (mercado IN ('EUA', 'BR')),
            ativo     TEXT NOT NULL,
            classe    TEXT NOT NULL DEFAULT '',
            segmento  TEXT NOT NULL DEFAULT '',
            data      TEXT NOT NULL,
            preco     REAL NOT NULL DEFAULT 0,
            qtd       REAL NOT NULL DEFAULT 0,
            total     REAL NOT NULL DEFAULT 0,
            dolar     REAL NOT NULL DEFAULT 0,
            imposto   REAL NOT NULL DEFAULT 0,
            criado_em TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.commit()
    return conn


_COLUNAS = "id, tipo, mercado, ativo, classe, segmento, data, preco, qtd, total, dolar, imposto"


def _ler(conn) -> list:
    """Todos os movimentos, na ordem em que valem as contas: data e, no mesmo dia, ordem de lançamento."""
    cur = conn.execute(f"SELECT {_COLUNAS} FROM movimentos ORDER BY data, id")
    nomes = [c[0] for c in cur.description]
    return [dict(zip(nomes, linha)) for linha in cur.fetchall()]


def _movimentos(user_id: int) -> list:
    if not _caminho(user_id).exists():   # quem nunca lançou não ganha um arquivo só por abrir a aba
        return []
    with closing(_conn(user_id)) as conn:
        return _ler(conn)


def _ordenar(movs: list) -> list:
    """Põe o movimento ainda sem id (o novo) no fim do próprio dia."""
    return sorted(movs, key=lambda m: (m["data"], float("inf") if m["id"] is None else m["id"]))


# ─── Contas ───────────────────────────────────────────────────────────────────

def _dbr(iso: str) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[0:4]}"


def _simular(movs: list, estrito: bool = True) -> tuple:
    """Percorre os movimentos em ordem e devolve (posições, vendas, meta).

    posições: {(mercado, ativo): {qtd, custo, custo_brl}} no fim; vendas: {id: custo, resultado e, nos
    EUA, total e resultado em reais}; meta: {(mercado, ativo): (tipo, segmento)} da última compra.
    Estrito (gravação): levanta ErroValidacao se alguma venda passar do que havia na carteira nesse
    dia. Tolerante (leitura): vende só o que havia, para a tela nunca quebrar.
    """
    pos, vendas, meta = {}, {}, {}
    for m in movs:
        chave = (m["mercado"], m["ativo"])
        eua = m["mercado"] == "EUA"
        if m["tipo"] == "compra":
            p = pos.setdefault(chave, {"qtd": 0.0, "custo": 0.0, "custo_brl": 0.0})
            p["qtd"] += m["qtd"]
            p["custo"] += m["total"]
            if eua:
                p["custo_brl"] += m["total"] * m["dolar"]
            meta[chave] = (m["classe"], m["segmento"])
        elif m["tipo"] == "venda":
            p = pos.get(chave) or {"qtd": 0.0, "custo": 0.0, "custo_brl": 0.0}
            disponivel, qtd = p["qtd"], m["qtd"]
            if qtd > disponivel + SOBRA_QTD:
                if estrito:
                    if disponivel <= SOBRA_QTD:
                        raise lanc._erro(f"Você não tem {m['ativo']} na carteira em {_dbr(m['data'])} para vender.")
                    raise lanc._erro(f"Venda de {lanc._enxuto(qtd, 8)} × {m['ativo']} em {_dbr(m['data'])}: "
                                     f"só há {lanc._enxuto(disponivel, 8)} na carteira nessa data.")
                qtd = disponivel
            zera = disponivel - qtd <= SOBRA_QTD
            fracao = 1.0 if zera else qtd / disponivel
            custo, custo_brl = p["custo"] * fracao, p["custo_brl"] * fracao
            if zera:
                p["qtd"] = p["custo"] = p["custo_brl"] = 0.0
            else:
                p["qtd"] -= qtd
                p["custo"] -= custo
                p["custo_brl"] -= custo_brl
            total_brl = m["total"] * m["dolar"] if eua else None
            vendas[m["id"]] = {
                "custo": custo, "resultado": m["total"] - custo,
                "total_brl": total_brl, "resultado_brl": total_brl - custo_brl if eua else None,
            }
    return pos, vendas, meta


def _plural(n: int, palavra: str) -> str:
    return f"{n} {palavra}" + ("" if n == 1 else "s")


def _carteira_de(movs: list) -> dict:
    """O que a tela espera de `onedrive.ler_dados`, calculado da lista de movimentos."""
    pos, _, meta = _simular(movs, estrito=False)
    itens = {"EUA": [], "BR": []}
    custo_brl_eua = 0.0
    for (mercado, ativo), p in pos.items():
        if p["qtd"] <= SOBRA_QTD:
            continue
        classe, segmento = meta[(mercado, ativo)]
        if mercado == "EUA":
            custo_brl_eua += p["custo_brl"]
        itens[mercado].append({
            "ativo": ativo, "tipo": classe, "segmento": segmento,
            "total": round(p["custo"], 2), "qtd": round(p["qtd"], 8),
            "preco_medio": round(p["custo"] / p["qtd"], 8),
            "dolar_medio": round(p["custo_brl"] / p["custo"], 6) if mercado == "EUA" and p["custo"] > 0 else 0.0,
        })
    totais = {}
    for mercado, lista in itens.items():
        totais[mercado] = round(sum(i["total"] for i in lista), 2)
        for i in lista:
            i["pct"] = round(i["total"] / totais[mercado], 6) if totais[mercado] else 0.0
        lista.sort(key=lambda i: (-i["total"], i["ativo"]))

    def proventos(mercado: str) -> dict:
        pagos = [m for m in movs if m["tipo"] == "dividendo" and m["mercado"] == mercado]
        return {"total": round(sum(m["total"] for m in pagos), 2),
                "imposto": round(sum(m["imposto"] for m in pagos), 2),
                "descricao": f"{_plural(len(pagos), 'pagamento')} registrado" + ("" if len(pagos) == 1 else "s")}

    eua, br = proventos("EUA"), proventos("BR")
    return {
        "modo": "app",
        "total_geral": round(custo_brl_eua + totais["BR"], 2),
        "carteira_eua": {"total": totais["EUA"], "descricao": _plural(len(itens["EUA"]), "ativo")},
        "carteira_brasil": {"total": totais["BR"], "descricao": _plural(len(itens["BR"]), "ativo")},
        "carteira_cripto": {"total": 0.0, "descricao": ""},
        "dividendos_eua": {"total": eua["total"], "descricao": eua["descricao"]},
        "imposto_eua": {"total": eua["imposto"], "descricao": ""},
        "proventos_br": br,
        "portfolio_eua": itens["EUA"],
        "portfolio_brasil": itens["BR"],
        "cripto": [],
        "atualizado_em": datetime.now(timezone.utc).isoformat(),
        "ultimo_lancamento": None,
    }


def _historico_de(movs: list) -> list:
    """Os movimentos no formato de `historico.interpretar`, do mais recente para o mais antigo."""
    _, vendas, meta = _simular(movs, estrito=False)
    registros = []
    for m in movs:
        eua = m["mercado"] == "EUA"
        classe, segmento = meta.get((m["mercado"], m["ativo"]), (m["classe"], m["segmento"]))
        r = {"id": m["id"], "mercado": m["mercado"], "tipo": m["tipo"], "ativo": m["ativo"], "data": m["data"]}
        if m["tipo"] == "compra":
            r.update(classe=m["classe"], segmento=m["segmento"], preco=m["preco"], qtd=m["qtd"], total=m["total"],
                     dolar=m["dolar"] if eua else None,
                     total_brl=round(m["total"] * m["dolar"], 2) if eua else None)
        elif m["tipo"] == "venda":
            v = vendas[m["id"]]
            r.update(classe=classe, segmento=segmento, preco=m["preco"], qtd=m["qtd"], total=m["total"],
                     dolar=m["dolar"] if eua else None,
                     total_brl=round(v["total_brl"], 2) if eua else None,
                     custo=round(v["custo"], 2), resultado=round(v["resultado"], 2),
                     resultado_brl=round(v["resultado_brl"], 2) if eua else None)
        else:
            r.update(segmento=segmento, dividendo=m["total"], imposto=m["imposto"])
        registros.append(r)
    historico._dividendos_por_venda(registros)
    registros.reverse()   # estável: no mesmo dia, o lançado por último aparece primeiro
    registros.sort(key=lambda r: r["data"], reverse=True)
    return registros


# ─── Leitura (para as rotas) ──────────────────────────────────────────────────

def ler_carteira(user_id: int) -> dict:
    return _carteira_de(_movimentos(user_id))


def ler_historico(user_id: int) -> dict:
    return {"linhas": _historico_de(_movimentos(user_id)),
            "atualizado_em": datetime.now(timezone.utc).isoformat()}


# ─── Lançar e excluir ─────────────────────────────────────────────────────────

def _ultima_compra(movs: list, mercado: str, ativo: str):
    return next((m for m in reversed(movs)
                 if m["tipo"] == "compra" and m["mercado"] == mercado and m["ativo"] == ativo), None)


def _classe_e_segmento(dados: dict, mercado: str, ultima) -> tuple:
    """Tipo do ativo e segmento de uma compra; em branco, repete os da última compra do mesmo papel."""
    classe = lanc._texto(dados.get("classe") or (ultima or {}).get("classe"), "Tipo", 12).upper()
    if mercado == "BR":
        classe = {"ACAO": "AÇÃO", "AÇAO": "AÇÃO", "ACÃO": "AÇÃO"}.get(classe, classe)
        if classe not in CLASSES_BR:
            raise lanc._erro("Tipo: use " + ", ".join(CLASSES_BR[:-1]) + " ou " + CLASSES_BR[-1] + ".")
    segmento = lanc._texto(dados.get("segmento") or (ultima or {}).get("segmento"), "Segmento")
    return classe, segmento


def _resumo(m: dict) -> str:
    moeda = "US$" if m["mercado"] == "EUA" else "R$"
    quando = _dbr(m["data"])
    rotulo = f"{_ROTULO_TIPO[m['tipo']]} {_NOME_MERCADO[m['mercado']]}"
    if m["tipo"] == "dividendo":
        return (f"{rotulo}: {m['ativo']} em {quando} ({moeda} {lanc._brl(m['total'])}, "
                f"imposto {moeda} {lanc._brl(m['imposto'])})")
    texto = (f"{rotulo}: {lanc._enxuto(m['qtd'], 8)} × {m['ativo']} a {moeda} {lanc._enxuto(m['preco'])} "
             f"em {quando} (total {moeda} {lanc._brl(m['total'])}")
    if m["mercado"] == "EUA":
        texto += f", dólar R$ {lanc._brl(m['dolar'], 4)}"
    return texto + ")"


def lancar(user_id: int, dados: dict) -> dict:
    """Valida e grava um movimento. Devolve {"id", "resumo", "avisos"}; ErroValidacao com a mensagem se algo falhar."""
    tipo_tela = dados.get("tipo")
    if tipo_tela not in TIPOS:
        raise lanc._erro("Tipo de lançamento inválido.")
    tipo, mercado = TIPOS[tipo_tela]
    eua = mercado == "EUA"
    ativo = lanc._ticker(dados.get("ativo"))
    data = lanc._data(dados.get("data"))
    avisos = []
    campos = {"tipo": tipo, "mercado": mercado, "ativo": ativo, "classe": "", "segmento": "",
              "data": data.isoformat(), "preco": 0.0, "qtd": 0.0, "total": 0.0, "dolar": 0.0, "imposto": 0.0}

    if tipo == "dividendo":
        valor = lanc._decimal(dados.get("dividendo"), "Dividendo")
        imposto = lanc._decimal(dados.get("imposto") if dados.get("imposto") not in (None, "") else 0,
                                "Imposto", positivo=False)
        if imposto > valor:
            raise lanc._erro("O imposto não pode ser maior que o dividendo.")
        campos.update(total=valor, imposto=imposto)
    else:
        preco = lanc._decimal(dados.get("preco"), "Preço")
        qtd = round(lanc._decimal(dados.get("qtd"), "Quantidade"), 8)
        campos.update(preco=preco, qtd=qtd, total=lanc._total(dados, preco, qtd))
        if eua:   # a consulta ao Banco Central é rede: fica antes de abrir a transação
            if dados.get("dolar") in (None, ""):
                dolar, usado = lanc.ptax_venda(data)
                if usado != data:
                    ate = "da compra" if tipo == "compra" else "da venda"
                    avisos.append(f"Dólar de {usado:%d/%m/%Y} (último dia com cotação até a data {ate}).")
            else:
                dolar = lanc._decimal(dados.get("dolar"), "Dólar", maximo=100)
            campos["dolar"] = dolar

    with closing(_conn(user_id)) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")   # ler, conferir e gravar juntos: dois toques seguidos não furam as contas
        try:
            movs = _ler(conn)
            if len(movs) >= MAX_MOVIMENTOS:
                raise lanc._erro(f"Limite de {MAX_MOVIMENTOS:,}".replace(",", ".") + " lançamentos atingido.")
            ultima = _ultima_compra(movs, mercado, ativo)
            if tipo == "compra":
                campos["classe"], campos["segmento"] = _classe_e_segmento(dados, mercado, ultima)
            elif tipo == "dividendo":
                if ultima is None:
                    raise lanc._erro(f"Registre antes uma compra de {ativo} em {_NOME_MERCADO[mercado]}.")
                campos["segmento"] = ultima["segmento"]
            _simular(_ordenar(movs + [{**campos, "id": None}]))   # levanta se alguma venda passar do que há
            cur = conn.execute(
                "INSERT INTO movimentos (tipo, mercado, ativo, classe, segmento, data, preco, qtd, total, dolar, imposto) "
                "VALUES (:tipo, :mercado, :ativo, :classe, :segmento, :data, :preco, :qtd, :total, :dolar, :imposto)",
                campos)
            novo_id = cur.lastrowid
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    logger.info("Investimento lançado (usuário %s): %s %s %s", user_id, tipo, mercado, ativo)
    return {"id": novo_id, "resumo": _resumo(campos), "avisos": avisos}


def excluir(user_id: int, mov_id: int) -> dict:
    """Apaga um movimento, se o que sobrar continuar fechando (nenhuma venda pode ficar sem papéis)."""
    if not _caminho(user_id).exists():
        raise lanc._erro("Esse lançamento não existe mais.")
    with closing(_conn(user_id)) as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            movs = _ler(conn)
            alvo = next((m for m in movs if m["id"] == mov_id), None)
            if alvo is None:
                raise lanc._erro("Esse lançamento não existe mais.")
            try:
                _simular([m for m in movs if m["id"] != mov_id])
            except wallet.ErroValidacao as e:
                raise lanc._erro(f"Não dá para excluir: {e} Exclua antes essa venda.")
            conn.execute("DELETE FROM movimentos WHERE id = ?", (mov_id,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    logger.info("Investimento excluído (usuário %s): %s %s %s", user_id, alvo["tipo"], alvo["mercado"], alvo["ativo"])
    return {"resumo": _resumo(alvo)}
