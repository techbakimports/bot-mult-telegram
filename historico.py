"""Histórico de investimentos para o Mini App (admin, só leitura): compras, vendas e dividendos.

Lê as abas de transações da planilha do OneDrive ("Trans EUA", "Trans Brasil", "Dividendos EUA" e
"Vendas EUA") e junta tudo numa lista só de registros, do mais recente para o mais antigo. Os
filtros (tipo, mercado, papel, período) ficam na tela: são poucas centenas de linhas.

As colunas são lidas por POSIÇÃO a partir do cabeçalho, não por nome: a aba de dividendos tem uma
tabela de resumo ao lado, com cabeçalhos repetidos ("Ativo", "Imposto"…), e um nome duplicado
sobrescreveria o da tabela principal.

Função síncrona (HTTP bloqueante): o webapp chama dentro de um executor.
"""
import logging
from datetime import date, datetime, timedelta, timezone

import onedrive

logger = logging.getLogger(__name__)

ABAS = ("Trans EUA", "Trans Brasil", "Dividendos EUA", "Vendas EUA")

# aba -> (primeira coluna do cabeçalho, nomes das colunas na ordem em que estão na planilha)
_COLUNAS = {
    "Trans EUA": ("Ativo", ("ativo", "classe", "segmento", "data", "preco", "qtd", "total", "dolar", "total_brl",
                            "operacao")),
    "Trans Brasil": ("Ativo", ("ativo", "classe", "segmento", "data", "preco", "qtd", "total")),
    "Dividendos EUA": ("Ativo", ("ativo", "segmento", "data", "imposto", "dividendo")),
    "Vendas EUA": ("Data", ("data", "ativo", "qtd", "preco", "venda", "custo", "resultado", "dolar", "venda_brl",
                            "custo_brl", "resultado_brl")),
}
_EPOCA_EXCEL = date(1899, 12, 30)
_SOBRA_QTD = 0.001   # resto de arredondamento que ainda conta como posição zerada


def _num(v) -> float:
    return round(float(v), 8) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _txt(v) -> str:
    return " ".join(str(v or "").split())


def _data(v):
    """Data ISO ('2026-12-07') a partir do serial do Excel ou de um datetime; None se não for data."""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 20000 < v < 80000:
        return (_EPOCA_EXCEL + timedelta(days=int(v))).isoformat()
    return None


def _linhas(grade, aba: str) -> list:
    """Linhas de dados da tabela da aba, como dicts, até o 'TOTAL' (ou o fim da aba).

    Linha sem a primeira célula (sobra de quem limpou as células em vez de excluir a linha da
    tabela) é pulada, não corta a leitura: o que vem depois dela continua valendo.
    """
    primeira, nomes = _COLUNAS[aba]
    linhas = grade.linhas
    for i, linha in enumerate(linhas):
        if primeira not in linha:
            continue
        c0 = linha.index(primeira)
        saida = []
        for resto in linhas[i + 1:]:
            celulas = tuple(resto[c0:c0 + len(nomes)])
            celulas += (None,) * (len(nomes) - len(celulas))
            if celulas[0] == "TOTAL":
                break
            if celulas[0] in (None, ""):
                if any(c not in (None, "", 0) for c in celulas[1:]):
                    logger.warning("%s: linha sem %s ignorada: %s", aba, primeira.lower(), celulas)
                continue
            saida.append(dict(zip(nomes, celulas)))
        return saida
    return []


def _vendas_detalhadas(grade) -> dict:
    """Vendas EUA por (data, ativo): o valor realmente recebido, o custo e o resultado de cada venda."""
    por_chave = {}
    for v in _linhas(grade, "Vendas EUA"):
        por_chave.setdefault((_data(v["data"]), _txt(v["ativo"]).upper()), []).append(v)
    return por_chave


def _compra(aba: str, l: dict) -> dict:
    eua = aba == "Trans EUA"
    return {
        "mercado": "EUA" if eua else "BR",
        "tipo": "compra",
        "ativo": _txt(l["ativo"]).upper(),
        "classe": _txt(l["classe"]),
        "segmento": _txt(l["segmento"]),
        "data": _data(l["data"]),
        "preco": _num(l["preco"]),
        "qtd": _num(l["qtd"]),
        "total": _num(l["total"]),
        "dolar": _num(l["dolar"]) if eua else None,
        "total_brl": _num(l["total_brl"]) if eua else None,
    }


def _venda(l: dict, detalhes: dict) -> dict:
    """Venda registrada em Trans EUA (a preço médio). Com a linha de Vendas EUA, mostra o valor real."""
    ativo, data, qtd = _txt(l["ativo"]).upper(), _data(l["data"]), abs(_num(l["qtd"]))
    candidatas = detalhes.get((data, ativo)) or []
    achada = min(candidatas, key=lambda v: abs(_num(v["qtd"]) - qtd), default=None)
    if achada is not None:
        candidatas.remove(achada)   # duas vendas do mesmo papel no mesmo dia: cada linha casa uma vez
    r = {
        "mercado": "EUA", "tipo": "venda", "ativo": ativo, "classe": _txt(l["classe"]),
        "segmento": _txt(l["segmento"]), "data": data, "qtd": qtd,
    }
    if achada is not None:
        r.update(preco=_num(achada["preco"]), total=_num(achada["venda"]), dolar=_num(achada["dolar"]),
                 total_brl=_num(achada["venda_brl"]), custo=_num(achada["custo"]),
                 resultado=_num(achada["resultado"]), resultado_brl=_num(achada["resultado_brl"]))
    else:   # sem o detalhe da venda: só dá para mostrar o custo (preço médio)
        r.update(preco=_num(l["preco"]), total=abs(_num(l["total"])), dolar=_num(l["dolar"]),
                 total_brl=abs(_num(l["total_brl"])), so_custo=True)
    return r


def _dividendo(l: dict) -> dict:
    return {
        "mercado": "EUA", "tipo": "dividendo", "ativo": _txt(l["ativo"]).upper(),
        "segmento": _txt(l["segmento"]), "data": _data(l["data"]),
        "dividendo": _num(l["dividendo"]), "imposto": _num(l["imposto"]),
    }


def _dividendos_por_venda(registros: list) -> None:
    """Põe em cada venda `dividendos`: o que o papel pagou, já sem imposto, pelas unidades vendidas.

    Recebe os registros na ordem em que foram lançados. Numa venda parcial vai a parte proporcional
    às unidades vendidas; o que for pago depois de o papel zerar ainda é da última venda. Cada papel
    conta no próprio mercado (o mesmo código nos EUA e no Brasil são papéis diferentes).
    """
    posicoes = {}
    for r in sorted(registros, key=lambda r: r["data"] or ""):
        p = posicoes.setdefault((r["mercado"], r["ativo"]), {"qtd": 0.0, "div": 0.0, "venda": None})
        if r["tipo"] == "compra":
            p["qtd"] += r["qtd"]
            p["venda"] = None
        elif r["tipo"] == "dividendo":
            liquido = r["dividendo"] - r["imposto"]
            if p["venda"] is None:
                p["div"] += liquido
            else:
                p["venda"]["dividendos"] = round(p["venda"]["dividendos"] + liquido, 8)
        else:
            zerou = p["qtd"] - r["qtd"] <= _SOBRA_QTD
            parte = p["div"] if zerou else p["div"] * r["qtd"] / p["qtd"]
            r["dividendos"] = round(parte, 8)
            p["div"] -= parte
            p["qtd"] = 0.0 if zerou else p["qtd"] - r["qtd"]
            p["venda"] = r if zerou else None


def interpretar(abas: dict) -> list:
    """{aba: grade} -> registros de compras, vendas e dividendos, do mais recente para o mais antigo."""
    detalhes = _vendas_detalhadas(abas["Vendas EUA"]) if "Vendas EUA" in abas else {}
    registros = []
    for l in _linhas(abas["Trans EUA"], "Trans EUA"):
        if _txt(l["operacao"]).casefold() == "venda":
            registros.append(_venda(l, detalhes))
        else:
            registros.append(_compra("Trans EUA", l))
    registros += [_compra("Trans Brasil", l) for l in _linhas(abas["Trans Brasil"], "Trans Brasil")]
    registros += [_dividendo(l) for l in _linhas(abas["Dividendos EUA"], "Dividendos EUA")]
    _dividendos_por_venda(registros)
    # estável: na mesma data, o lançamento mais recente (mais abaixo na planilha) vem primeiro
    registros.reverse()
    registros.sort(key=lambda r: r["data"] or "", reverse=True)
    return registros


def ler() -> dict:
    """Lê a planilha e devolve {"linhas": [...], "atualizado_em": ISO}. Levanta exceção se falhar."""
    abas = onedrive.ler_abas(ABAS)
    return {"linhas": interpretar(abas), "atualizado_em": datetime.now(timezone.utc).isoformat()}
