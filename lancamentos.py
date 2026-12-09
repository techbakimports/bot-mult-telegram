"""Lançamentos de investimentos pelo Mini App (fase 2): valida o pedido e grava na planilha do OneDrive.

Compra EUA, compra Brasil e dividendo EUA. Quem grava é o Excel Online (onedrive.Sessao), então
fórmulas, formatos e a linha TOTAL de baixo continuam certos; este módulo só decide *o que* gravar.

Funções síncronas (HTTP bloqueante): o webapp chama dentro de um executor. As gravações andam
uma por vez (_trava) e o último lançamento fica em lancamentos_log.json para o "desfazer".
"""
import json
import logging
import math
import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

import agenda
import onedrive
import wallet

logger = logging.getLogger(__name__)

LOG_FILE = Path(__file__).parent / "lancamentos_log.json"
PTAX_URL = ("https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/"
            "CotacaoDolarDia(dataCotacao=@dataCotacao)?@dataCotacao='{:%m-%d-%Y}'&$format=json")
TIMEOUT_PTAX_S = 15
DIAS_PTAX_VOLTA = 7          # sem cotação no dia (fim de semana/feriado): usa o último dia útil
DATA_MINIMA = date(2000, 1, 1)
TOLERANCIA_TOTAL = 0.02      # o total digitado pode diferir de preço×qtd por até 2% (ou R$ 0,05)

_trava = threading.Lock()    # uma gravação por vez: as chamadas rodam em threads do executor
_cache_ptax = {}             # data -> cotação de venda (só dias com cotação)

TIPOS = {
    "compra_eua": {"tabela": "Trans_EUA", "rotulo": "Compra EUA"},
    "compra_br": {"tabela": "Trans_BR", "rotulo": "Compra Brasil"},
    "dividendo_eua": {"tabela": "Div_EUA", "rotulo": "Dividendo EUA"},
}


# ─── Validação ────────────────────────────────────────────────────────────────

def _erro(msg: str):
    return wallet.ErroValidacao(msg)


def _decimal(valor, campo: str, positivo: bool = True, maximo: float = 1e9) -> float:
    """Número em pt-BR ('1.234,56'), com ponto decimal ('74.9158') ou já numérico."""
    if isinstance(valor, bool) or valor is None or valor == "":
        raise _erro(f"{campo}: informe um número.")
    if isinstance(valor, (int, float)):
        n = float(valor)
    elif isinstance(valor, str):
        t = re.sub(r"(?i)\s|r\$|us\$", "", valor)
        if "," in t:
            t = t.replace(".", "").replace(",", ".")
        try:
            n = float(t)
        except ValueError:
            raise _erro(f"{campo}: número inválido.")
    else:
        raise _erro(f"{campo}: número inválido.")
    if not math.isfinite(n) or n > maximo or n < 0:
        raise _erro(f"{campo}: valor fora do permitido.")
    if positivo and n <= 0:
        raise _erro(f"{campo}: precisa ser maior que zero.")
    return n


def _texto(valor, campo: str, maximo: int = 40) -> str:
    t = " ".join(str(valor or "").split())
    if not t:
        raise _erro(f"{campo}: preencha este campo.")
    if len(t) > maximo or re.search(r"[\x00-\x1f\x7f]", t):
        raise _erro(f"{campo}: texto inválido.")
    if t[0] in "=+-@":   # o Excel trataria como fórmula
        raise _erro(f"{campo}: não pode começar com {t[0]!r}.")
    return t


def _ticker(valor) -> str:
    t = str(valor or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,11}", t):
        raise _erro("Ativo: use só letras, números, ponto ou hífen (ex.: VICI, HGLG11).")
    return t


def _data(valor) -> date:
    t = str(valor or "").strip()
    try:
        d = datetime.strptime(t, "%d/%m/%Y").date() if "/" in t else date.fromisoformat(t)
    except ValueError:
        raise _erro("Data inválida.")
    if d < DATA_MINIMA:
        raise _erro("Data inválida.")
    if d > agenda.hoje():
        raise _erro("A data não pode ser no futuro.")
    return d


def _serial(d: date) -> int:
    """Número de série de data do Excel."""
    return (d - date(1899, 12, 30)).days


def _brl(n: float, casas: int = 2) -> str:
    return f"{n:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _enxuto(n: float, casas: int = 4) -> str:
    """Quantidade/preço sem zeros sobrando à direita (2,0000 -> 2; 74,9158 fica)."""
    t = _brl(n, casas)
    return t.rstrip("0").rstrip(",") if "," in t else t


def _conhecido(ativos: list, ticker: str):
    return next((a for a in ativos or [] if str(a.get("ativo", "")).upper() == ticker), None)


# ─── Dólar (PTAX de venda, Banco Central) ─────────────────────────────────────

def _ptax_dia(d: date):
    if d not in _cache_ptax:
        resp = requests.get(PTAX_URL.format(d), timeout=TIMEOUT_PTAX_S)
        resp.raise_for_status()
        itens = resp.json().get("value", [])
        if not itens:
            return None
        _cache_ptax[d] = float(itens[0]["cotacaoVenda"])
    return _cache_ptax[d]


def ptax_venda(d: date) -> tuple:
    """(cotação, dia usado): sem cotação no dia, cai para o último dia útil anterior."""
    try:
        for k in range(DIAS_PTAX_VOLTA + 1):
            dia = d - timedelta(days=k)
            valor = _ptax_dia(dia)
            if valor:
                return valor, dia
    except (requests.RequestException, ValueError, KeyError):
        logger.warning("Falha ao consultar a PTAX no Banco Central", exc_info=True)
        raise _erro("Não consegui consultar o dólar no Banco Central agora. Informe o valor manualmente.")
    raise _erro("O Banco Central não tem cotação perto dessa data. Informe o dólar manualmente.")


def ptax(data) -> dict:
    """Para a tela: dólar da data pedida e, se for outro dia, qual dia foi usado."""
    d = _data(data)
    valor, usado = ptax_venda(d)
    return {"dolar": valor, "data_usada": usado.isoformat()}


# ─── Montagem da linha ────────────────────────────────────────────────────────

def _total(dados: dict, preco: float, qtd: float) -> float:
    calculado = round(preco * qtd, 2)
    if dados.get("total") in (None, ""):
        return calculado
    digitado = _decimal(dados.get("total"), "Total")
    if abs(digitado - calculado) > max(0.05, calculado * TOLERANCIA_TOTAL):
        raise _erro(f"Total: preço × quantidade dá {_brl(calculado)}; confira os valores.")
    return round(digitado, 2)


def _avisos_ativo(avisos: list, conhecido, ativo: str, aba: str, segmento: str, classe: str = None) -> None:
    if conhecido is None:
        avisos.append(f"{ativo} não está na aba {aba}. O lançamento foi gravado, mas adicione o ativo "
                      f"na lista dessa aba para ele entrar nos totais.")
        return
    if segmento and conhecido.get("segmento") and conhecido["segmento"] != segmento:
        avisos.append(f"A aba {aba} lista {ativo} no segmento {conhecido['segmento']}, não {segmento}.")
    if classe and conhecido.get("tipo") and conhecido["tipo"] != classe:
        avisos.append(f"A aba {aba} lista {ativo} como {conhecido['tipo']}, não {classe}.")


def _montar_compra_eua(dados: dict, ativos_eua: list) -> dict:
    ativo = _ticker(dados.get("ativo"))
    conhecido = _conhecido(ativos_eua, ativo)
    classe = _texto(dados.get("classe") or (conhecido or {}).get("tipo"), "Tipo", 12).upper()
    segmento = _texto(dados.get("segmento") or (conhecido or {}).get("segmento"), "Segmento")
    data = _data(dados.get("data"))
    preco = _decimal(dados.get("preco"), "Preço")
    qtd = round(_decimal(dados.get("qtd"), "Quantidade"), 8)
    total = _total(dados, preco, qtd)
    avisos = []
    if dados.get("dolar") in (None, ""):
        dolar, usado = ptax_venda(data)
        if usado != data:
            avisos.append(f"Dólar de {usado:%d/%m/%Y} (último dia com cotação até a data do aporte).")
    else:
        dolar = _decimal(dados.get("dolar"), "Dólar", maximo=100)
    _avisos_ativo(avisos, conhecido, ativo, "Portfólio EUA", segmento, classe)
    return {
        "tabela": "Trans_EUA",
        # a 9ª coluna (Total em R$) é calculada pelo Excel: None deixa por conta dele
        "valores": [ativo, classe, segmento, _serial(data), preco, qtd, total, dolar, None, "Compra"],
        "resumo": f"Compra EUA: {_enxuto(qtd, 8)} × {ativo} a US$ {_enxuto(preco)}"
                  f" em {data:%d/%m/%Y} (total US$ {_brl(total)}, dólar R$ {_brl(dolar, 4)})",
        "avisos": avisos,
    }


def _montar_compra_br(dados: dict, ativos_br: list) -> dict:
    ativo = _ticker(dados.get("ativo"))
    conhecido = _conhecido(ativos_br, ativo)
    classe = _texto(dados.get("classe") or (conhecido or {}).get("tipo"), "Tipo", 12).upper()
    classe = {"ACAO": "AÇÃO", "AÇAO": "AÇÃO", "ACÃO": "AÇÃO"}.get(classe, classe)
    if classe not in ("FII", "AÇÃO"):
        raise _erro("Tipo: use FII ou AÇÃO.")
    segmento = _texto(dados.get("segmento") or (conhecido or {}).get("segmento"), "Segmento")
    data = _data(dados.get("data"))
    preco = _decimal(dados.get("preco"), "Preço")
    qtd = round(_decimal(dados.get("qtd"), "Quantidade"), 8)
    total = _total(dados, preco, qtd)
    avisos = []
    _avisos_ativo(avisos, conhecido, ativo, "Portfólio Brasil", segmento, classe)
    return {
        "tabela": "Trans_BR",
        "valores": [ativo, classe, segmento, _serial(data), preco, qtd, total],
        "resumo": f"Compra Brasil: {_enxuto(qtd, 8)} × {ativo} a R$ {_brl(preco)}"
                  f" em {data:%d/%m/%Y} (total R$ {_brl(total)})",
        "avisos": avisos,
    }


def _montar_dividendo_eua(dados: dict, ativos_eua: list) -> dict:
    ativo = _ticker(dados.get("ativo"))
    conhecido = _conhecido(ativos_eua, ativo)
    segmento = _texto(dados.get("segmento") or (conhecido or {}).get("segmento"), "Segmento")
    data = _data(dados.get("data"))
    dividendo = _decimal(dados.get("dividendo"), "Dividendo")
    imposto = _decimal(dados.get("imposto") if dados.get("imposto") not in (None, "") else 0,
                       "Imposto", positivo=False)
    if imposto > dividendo:
        raise _erro("O imposto não pode ser maior que o dividendo.")
    avisos = []
    _avisos_ativo(avisos, conhecido, ativo, "Portfólio EUA", segmento)
    return {
        "tabela": "Div_EUA",
        "valores": [ativo, segmento, _serial(data), imposto, dividendo],
        "resumo": f"Dividendo EUA: {ativo} em {data:%d/%m/%Y} (US$ {_brl(dividendo)}, imposto US$ {_brl(imposto)})",
        "avisos": avisos,
    }


def montar(dados: dict, ativos_eua: list = None, ativos_br: list = None) -> dict:
    """Valida o pedido e devolve {tabela, valores, resumo, avisos}. Não grava nada."""
    tipo = dados.get("tipo")
    if tipo == "compra_eua":
        return _montar_compra_eua(dados, ativos_eua)
    if tipo == "compra_br":
        return _montar_compra_br(dados, ativos_br)
    if tipo == "dividendo_eua":
        return _montar_dividendo_eua(dados, ativos_eua)
    raise _erro("Tipo de lançamento inválido.")


# ─── Gravação e desfazer ──────────────────────────────────────────────────────

def _igual(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return str(a).strip().casefold() == str(b).strip().casefold()


def _linha_igual(linha: list, valores: list, so_digitados: bool) -> bool:
    """Compara com a linha pedida; colunas None (calculadas) ficam de fora quando so_digitados."""
    if len(linha) != len(valores):
        return False
    return all(_igual(a, b) for a, b in zip(linha, valores) if not (so_digitados and b is None))


def _ler_log():
    try:
        return json.loads(LOG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _gravar_log(entrada) -> None:
    if entrada is None:
        LOG_FILE.unlink(missing_ok=True)
        return
    tmp = LOG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(entrada, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, LOG_FILE)


def ultimo() -> dict:
    """O que o botão 'Desfazer' vai desfazer (ou None)."""
    e = _ler_log()
    return {"id": e["id"], "resumo": e["resumo"], "quando": e["quando"]} if e else None


def _checar_gravacao() -> None:
    if not onedrive.configurado() or not onedrive.conectado():
        raise _erro("O OneDrive não está conectado.")
    if not onedrive.pode_gravar():
        raise _erro("Falta autorizar a gravação no OneDrive (botão \"Autorizar gravação\").")


def _falha_graph(e: Exception):
    """Transforma falha do Excel Online/rede em mensagem para a tela."""
    if isinstance(e, onedrive.ErroGraph):
        logger.warning("Excel Online recusou a gravação: %s", e)
        return _erro(f"A planilha não aceitou a gravação ({e}). Confira se ela abre normalmente no Excel Online.")
    logger.warning("Falha de rede ao gravar na planilha", exc_info=True)
    return _erro("Sem resposta do OneDrive. Confira na planilha se o lançamento entrou antes de tentar de novo.")


def _reler(sessao) -> dict:
    """Totais novos, lidos na mesma sessão da gravação (fora dela, a leitura pode vir de antes da
    gravação por alguns segundos). None se falhar: a gravação já valeu, o chamador ressincroniza."""
    try:
        return onedrive.ler_dados(sessao.id)
    except Exception:
        logger.warning("Gravou, mas não consegui reler a planilha", exc_info=True)
        return None


def lancar(dados: dict, ativos_eua: list = None, ativos_br: list = None) -> dict:
    """Valida e grava. Devolve {"resumo", "avisos", "dados"} (dados = leitura nova da planilha, ou None);
    ErroValidacao com a mensagem se algo falhar."""
    item = montar(dados, ativos_eua, ativos_br)
    _checar_gravacao()
    with _trava:
        try:
            with onedrive.Sessao() as s:
                recentes = s.tabela_dados(item["tabela"])["values"][-30:]
                if any(_linha_igual(l, item["valores"], True) for l in recentes):
                    item["avisos"].append("Já havia um lançamento idêntico recente. Se foi sem querer, use Desfazer.")
                gravada = s.tabela_adicionar(item["tabela"], item["valores"])
                novos_dados = _reler(s)
        except (onedrive.ErroGraph, requests.RequestException) as e:
            raise _falha_graph(e)
        entrada = {
            "id": datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f"),
            "quando": datetime.now(timezone.utc).isoformat(),
            "tabela": item["tabela"],
            "valores": gravada["values"][0],   # como o Excel guardou (inclui as colunas calculadas)
            "resumo": item["resumo"],
        }
        _gravar_log(entrada)
    logger.info("Lançamento gravado na planilha: %s", item["resumo"])
    return {"resumo": item["resumo"], "avisos": item["avisos"], "dados": novos_dados}


def desfazer() -> dict:
    """Remove da planilha o último lançamento feito por aqui, achando a linha pelos valores."""
    entrada = _ler_log()
    if not entrada:
        raise _erro("Não há lançamento para desfazer.")
    _checar_gravacao()
    with _trava:
        try:
            with onedrive.Sessao() as s:
                linhas = s.tabela_dados(entrada["tabela"])["values"]
                indice = next((i for i in range(len(linhas) - 1, -1, -1)
                               if _linha_igual(linhas[i], entrada["valores"], False)), None)
                if indice is None:
                    raise _erro("Essa linha não está mais na planilha (foi alterada ou apagada por lá).")
                s.tabela_remover(entrada["tabela"], indice)
                novos_dados = _reler(s)
        except (onedrive.ErroGraph, requests.RequestException) as e:
            raise _falha_graph(e)
        _gravar_log(None)
    logger.info("Lançamento desfeito: %s", entrada["resumo"])
    return {"resumo": entrada["resumo"], "dados": novos_dados}
