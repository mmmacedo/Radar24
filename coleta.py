"""Baixa os feeds e sitemaps de fontes.yaml e acumula os itens por dia de publicação.

Os feeds RSS só mostram as matérias mais recentes (o G1 cobre cerca de 2 horas).
Por isso, onde o site publica um sitemap de notícias (lista feita para o Google com
as matérias das últimas 48 horas), ele também é lido: assim uma coleta só, à
meia-noite, cobre o dia anterior inteiro. Cada coleta guarda tudo o que viu em
dados/AAAA-MM-DD.json (dia de publicação no fuso configurado).
"""
from __future__ import annotations

import calendar
import gzip
import html
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import feedparser
import truststore

# Valida os certificados pelo Windows, não pelo OpenSSL do Python. O OpenSSL pode usar a cópia
# vencida da raiz ISRG Root X2 que o Windows guarda e recusar sites da Let's Encrypt
# ("certificate has expired"). A verificação continua ligada.
truststore.inject_into_ssl()

AGENTE = "Mozilla/5.0 (noticias-de-ontem; leitor RSS pessoal)"
NAVEGADOR = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
_NS_SITEMAP = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
_NS_NEWS = "{http://www.google.com/schemas/sitemap-news/0.9}"

# Alguns feeds brasileiros (ex.: UOL) escrevem a data em português:
# "Sex, 18 Dez 2026 15:39:11 -0200". O feedparser não entende isso.
_PT_EN = {
    "dom": "Sun", "seg": "Mon", "ter": "Tue", "qua": "Wed", "qui": "Thu", "sex": "Fri", "sáb": "Sat", "sab": "Sat",
    "jan": "Jan", "fev": "Feb", "mar": "Mar", "abr": "Apr", "mai": "May", "jun": "Jun",
    "jul": "Jul", "ago": "Aug", "set": "Sep", "out": "Oct", "nov": "Nov", "dez": "Dec",
}


def _limpar(texto: str) -> str:
    texto = re.sub(r"<[^>]+>", " ", texto or "")
    return re.sub(r"\s+", " ", html.unescape(texto)).strip()


def _data_em_portugues(texto: str) -> datetime | None:
    traduzido = re.sub(r"[A-Za-zÀ-ú]+", lambda m: _PT_EN.get(m.group(0).lower(), m.group(0)), texto)
    try:
        data = parsedate_to_datetime(traduzido)
    except (TypeError, ValueError, IndexError):
        return None
    return data if data.tzinfo else data.replace(tzinfo=timezone.utc)


def _data_publicacao(entrada) -> datetime | None:
    for campo in ("published", "updated"):
        valor = entrada.get(f"{campo}_parsed")
        if valor:
            return datetime.fromtimestamp(calendar.timegm(valor), tz=timezone.utc)
        texto = entrada.get(campo)
        if texto:
            data = _data_em_portugues(texto)
            if data:
                return data.astimezone(timezone.utc)
    return None


def _item(fonte: dict, titulo: str, resumo: str, link: str, publicado: datetime, fuso: ZoneInfo, origem: str) -> dict:
    return {
        "fonte": fonte["nome"],
        "grupo": fonte.get("grupo", fonte["nome"]),
        "pais": fonte["pais"],
        "idioma": fonte.get("idioma", "?"),
        "tipo": fonte.get("tipo", "nacional"),
        "estatal": bool(fonte.get("estatal", False)),
        "titulo": _limpar(titulo),
        "resumo": _limpar(resumo)[:500],
        "link": link,
        "publicado": publicado.isoformat(),
        "dia": publicado.astimezone(fuso).date().isoformat(),
        "origem": origem,
    }


def _ler_rss(fonte: dict, fuso: ZoneInfo) -> list[dict]:
    feed = feedparser.parse(fonte["url"], agent=AGENTE)
    if not feed.entries:
        raise RuntimeError(f"RSS sem itens (status={getattr(feed, 'status', '?')})")
    itens = []
    for entrada in feed.entries:
        publicado = _data_publicacao(entrada)
        if publicado is not None:
            itens.append(_item(fonte, entrada.get("title", ""), entrada.get("summary", ""),
                               entrada.get("link", ""), publicado, fuso, "rss"))
    return itens


def _data_iso(texto: str, fuso: ZoneInfo) -> datetime | None:
    """Data com hora e sem fuso conta como UTC. Data só de dia (ex.: Aos Fatos) é o dia no nosso
    fuso: lida como UTC, a meia-noite cairia no dia anterior."""
    texto = (texto or "").strip()
    if not texto:
        return None
    try:
        data = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    if data.tzinfo:
        return data
    return data.replace(tzinfo=fuso if re.fullmatch(r"\d{4}-\d{2}-\d{2}", texto) else timezone.utc)


def _titulo_do_link(link: str) -> str:
    """Sitemaps comuns (ex.: G1) não trazem título: usa o final do endereço."""
    trecho = link.rstrip("/").rsplit("/", 1)[-1]
    trecho = re.sub(r"\.(g?html?|ghtml)$", "", trecho)
    return trecho.replace("-", " ").strip().capitalize()


def _ler_sitemap(fonte: dict, url: str, fuso: ZoneInfo, dia_fixo: date | None = None) -> list[dict]:
    """Lê um sitemap. Com dia_fixo (sitemap de um dia só, ex.: G1), todos os itens
    contam como daquele dia, porque a data do sitemap comum é a da última alteração."""
    pedido = urllib.request.Request(url, headers={"User-Agent": NAVEGADOR, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(pedido, timeout=60) as resposta:
        conteudo = resposta.read()
    if conteudo[:2] == b"\x1f\x8b":
        conteudo = gzip.decompress(conteudo)
    # Aos Fatos declara o namespace do sitemap com https://; o padrão é http://.
    conteudo = conteudo.replace(b"https://www.sitemaps.org/schemas/", b"http://www.sitemaps.org/schemas/")
    raiz = ET.fromstring(conteudo)
    filtro = fonte.get("sitemap_filtro")
    itens = []
    for url_el in raiz.iter(f"{_NS_SITEMAP}url"):
        link = (url_el.findtext(f"{_NS_SITEMAP}loc") or "").strip()
        if not link or (filtro and filtro not in link):
            continue
        noticia = url_el.find(f"{_NS_NEWS}news")
        titulo, publicado = "", None
        if noticia is not None:
            titulo = noticia.findtext(f"{_NS_NEWS}title") or ""
            publicado = _data_iso(noticia.findtext(f"{_NS_NEWS}publication_date"), fuso)
        if publicado is None:
            publicado = _data_iso(url_el.findtext(f"{_NS_SITEMAP}lastmod"), fuso)
        if publicado is None:
            continue
        item = _item(fonte, titulo or _titulo_do_link(link), "", link, publicado, fuso, "sitemap")
        if dia_fixo is not None:
            item["dia"] = dia_fixo.isoformat()
        itens.append(item)
    return itens


def _urls_sitemap(fonte: dict, dia: date) -> list[tuple[str, date | None]]:
    """Endereços que mudam com a data usam {dia:%Y/%m/%d} etc. e valem para o dia alvo."""
    valor = fonte.get("sitemap") or []
    urls = [valor] if isinstance(valor, str) else list(valor)
    return [(u.format(dia=dia), dia if "{dia" in u else None) for u in urls]


def baixar_fonte(fonte: dict, fuso: ZoneInfo, dia: date) -> tuple[list[dict], str | None]:
    """Lê o RSS e os sitemaps da fonte. Retorna (itens com data, erros ou None)."""
    itens, erros = [], []
    if fonte.get("url"):
        try:
            itens += _ler_rss(fonte, fuso)
        except Exception as erro:  # rede, parse etc.
            erros.append(f"RSS: {erro}")
    for url, dia_fixo in _urls_sitemap(fonte, dia):
        try:
            itens += _ler_sitemap(fonte, url, fuso, dia_fixo)
        except Exception as erro:
            erros.append(f"sitemap {url}: {erro}")
    return itens, ("; ".join(erros) or None)


def coletar(fontes: list[dict], fuso: ZoneInfo, dia: date) -> tuple[list[dict], dict[str, str]]:
    """Baixa todas as fontes em paralelo. `dia` é o dia alvo (para sitemaps por data).
    Retorna (itens, erros por fonte)."""
    itens, erros = [], {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        resultados = pool.map(lambda f: (f, *baixar_fonte(f, fuso, dia)), fontes)
        for fonte, itens_fonte, erro in resultados:
            itens.extend(itens_fonte)
            if erro:
                erros[fonte["nome"]] = erro
    return itens, erros


def _chave(item: dict) -> str:
    # O mesmo link pode vir do RSS e do sitemap, com parâmetros de rastreio diferentes.
    link = (item["link"] or "").split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return link or f"{item['fonte']}|{item['titulo']}"


def acumular(itens: list[dict], pasta: Path) -> dict[str, int]:
    """Junta os itens novos aos já guardados em pasta/AAAA-MM-DD.json.
    Retorna quantos itens novos entraram em cada dia."""
    pasta.mkdir(parents=True, exist_ok=True)
    por_dia: dict[str, list[dict]] = {}
    for item in itens:
        por_dia.setdefault(item["dia"], []).append(item)
    novos = {}
    for dia, itens_dia in sorted(por_dia.items()):
        arquivo = pasta / f"{dia}.json"
        guardados = json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.exists() else []
        vistos = {_chave(i) for i in guardados}
        antes = len(guardados)
        for item in itens_dia:
            if _chave(item) not in vistos:
                vistos.add(_chave(item))
                guardados.append(item)
        if len(guardados) > antes:
            arquivo.write_text(json.dumps(guardados, ensure_ascii=False, indent=1), encoding="utf-8")
            novos[dia] = len(guardados) - antes
    return novos


_META = re.compile(r"<meta\s+[^>]*?(?:property|name)=[\"'](og:title|og:description|description)[\"'][^>]*>", re.I)
_CONTEUDO = re.compile(r"content=([\"'])(.*?)\1", re.I | re.S)


def _buscar_descricao(link: str) -> dict:
    """Lê o título e a descrição (og:title, og:description) da página da matéria."""
    pedido = urllib.request.Request(link, headers={"User-Agent": NAVEGADOR})
    with urllib.request.urlopen(pedido, timeout=20) as resposta:
        pagina = resposta.read(400_000).decode("utf-8", "ignore")
    achados = {}
    for meta in _META.finditer(pagina):
        conteudo = _CONTEUDO.search(meta.group(0))
        if conteudo:
            achados.setdefault(meta.group(1).lower(), html.unescape(conteudo.group(2)).strip())
    return {"titulo": achados.get("og:title", ""),
            "resumo": achados.get("og:description") or achados.get("description", "")}


def enriquecer(itens: list[dict], cache: Path) -> None:
    """Matérias de sitemap só têm título (às vezes tirado do endereço, sem acentos).
    Busca o título e a descrição da página das que estão sem resumo, guardando em
    cache para não repetir. Altera os itens no lugar."""
    textos = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    faltando = list(dict.fromkeys(
        i["link"] for i in itens if not i.get("resumo") and i.get("link") and i["link"] not in textos))
    if faltando:
        print(f"Buscando a descrição de {len(faltando)} matérias...")

        def buscar(link):
            try:
                return link, _buscar_descricao(link)
            except Exception:
                return link, {"titulo": "", "resumo": ""}

        with ThreadPoolExecutor(max_workers=12) as pool:
            textos.update(dict(pool.map(buscar, faltando)))
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(textos, ensure_ascii=False, indent=1), encoding="utf-8")
    for item in itens:
        extra = textos.get(item.get("link"))
        if extra and not item.get("resumo"):
            item["resumo"] = _limpar(extra["resumo"])[:500]
            if extra["titulo"] and item.get("origem") == "sitemap":
                item["titulo"] = _limpar(extra["titulo"])


def itens_do_dia(pasta: Path, dia: date) -> list[dict]:
    arquivo = pasta / f"{dia}.json"
    return json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.exists() else []
