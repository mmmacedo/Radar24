"""Testa se cada feed de fontes.yaml responde e quantos itens traz.
Uso: pip install pyyaml feedparser  &&  python checar_feeds.py
"""
import feedparser, yaml

with open("fontes.yaml", encoding="utf-8") as f:
    fontes = yaml.safe_load(f)["fontes"]

for fonte in fontes:
    d = feedparser.parse(fonte["url"], agent="Mozilla/5.0 noticias-de-ontem")
    status = getattr(d, "status", "erro")
    n = len(d.entries)
    ok = "OK  " if n > 0 else "FALHOU"
    print(f"{ok} {fonte['pais']:3} {fonte['nome']:18} status={status} itens={n}")
