"""Baixa os feeds de fontes.yaml e guarda so os itens publicados no dia alvo."""
from __future__ import annotations

import calendar
import html
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import feedparser

AGENTE = "Mozilla/5.0 (noticias-de-ontem; leitor RSS pessoal)"


def _limpar(texto: str) -> str:
    texto = re.sub(r"<[^>]+>", " ", texto or "")
    return re.sub(r"\s+", " ", html.unescape(texto)).strip()


def _data_publicacao(entrada) -> datetime | None:
    for campo in ("published_parsed", "updated_parsed"):
        valor = entrada.get(campo)
        if valor:
            return datetime.fromtimestamp(calendar.timegm(valor), tz=timezone.utc)
    return None


def baixar_fonte(fonte: dict, dia: date, fuso: ZoneInfo) -> tuple[list[dict], str | None]:
    """Retorna (itens do dia, erro ou None)."""
    try:
        feed = feedparser.parse(fonte["url"], agent=AGENTE)
    except Exception as erro:  # rede, parse etc.
        return [], str(erro)
    if not feed.entries:
        return [], f"sem itens (status={getattr(feed, 'status', '?')})"

    itens = []
    for entrada in feed.entries:
        publicado = _data_publicacao(entrada)
        if publicado is None or publicado.astimezone(fuso).date() != dia:
            continue
        itens.append({
            "fonte": fonte["nome"],
            "grupo": fonte.get("grupo", fonte["nome"]),
            "pais": fonte["pais"],
            "idioma": fonte.get("idioma", "?"),
            "tipo": fonte.get("tipo", "nacional"),
            "estatal": bool(fonte.get("estatal", False)),
            "titulo": _limpar(entrada.get("title", "")),
            "resumo": _limpar(entrada.get("summary", ""))[:500],
            "link": entrada.get("link", ""),
            "publicado": publicado.isoformat(),
        })
    return itens, None


def coletar(fontes: list[dict], dia: date, fuso: ZoneInfo) -> tuple[list[dict], dict[str, str]]:
    """Baixa todas as fontes em paralelo. Retorna (itens, erros por fonte)."""
    itens, erros = [], {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        resultados = pool.map(lambda f: (f, *baixar_fonte(f, dia, fuso)), fontes)
        for fonte, itens_fonte, erro in resultados:
            itens.extend(itens_fonte)
            if erro:
                erros[fonte["nome"]] = erro
    # Remove duplicatas do mesmo link (alguns feeds repetem itens).
    vistos, unicos = set(), []
    for item in itens:
        chave = item["link"] or (item["fonte"], item["titulo"])
        if chave not in vistos:
            vistos.add(chave)
            unicos.append(item)
    return unicos, erros
