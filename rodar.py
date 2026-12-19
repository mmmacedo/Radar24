"""Notícias de ontem: coleta os feeds, agrupa por fato e gera um relatório.

Uso:
    python rodar.py                    # coleta (RSS + sitemaps) e gera o relatório de ontem
    python rodar.py --so-coletar       # só coleta e acumula
    python rodar.py --dia 2026-12-16   # um dia específico
    python rodar.py --modelo simples   # sem baixar modelo de IA (só para testes)
    python rodar.py --sem-coletar      # usa só o que já foi acumulado em dados/
    python rodar.py --entrada itens.json  # usa um JSON de itens qualquer
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from agrupamento import MODELO_PADRAO, agrupar, selecionar
from coleta import acumular, coletar, enriquecer, itens_do_dia

PASTA = Path(__file__).resolve().parent


def relatorio_md(dia: date, avaliados: list[dict], erros: dict, regras: dict, itens: list[dict]) -> str:
    linhas = [f"# Notícias de ontem: {dia.strftime('%d/%m/%Y')}", ""]
    for categoria, plural in (("nacional", "nacionais"), ("internacional", "internacionais")):
        aprovados = [a for a in avaliados if a["aprovado"] and a["categoria"] == categoria]
        limite = regras["limite_diario"][plural]
        linhas.append(f"## {plural.capitalize()} ({len(aprovados)} aprovados, mostrando até {limite})")
        linhas.append("")
        for a in aprovados[:limite]:
            marcas = []
            if a["comparar_paises"]:
                marcas.append("comparar países")
            if a["tem_checagem"]:
                marcas.append("tem matéria de checagem")
            extra = f" [{', '.join(marcas)}]" if marcas else ""
            linhas.append(f"### {a['titulo_representativo']}{extra}")
            linhas.append(f"{a['n_veiculos']} veículos, países: {', '.join(a['paises'])}")
            for m in a["materias"]:
                estatal = " (estatal)" if m["estatal"] else ""
                linhas.append(f"- **{m['pais']} · {m['fonte']}{estatal}:** [{m['titulo']}]({m['link']})")
            linhas.append("")
    quase = [a for a in avaliados if not a["aprovado"] and a["n_veiculos"] >= 2][:10]
    if quase:
        linhas += ["## Quase entraram", ""]
        linhas += [f"- {a['titulo_representativo']} ({a['motivo_descarte']})" for a in quase]
        linhas.append("")
    if erros:
        linhas += ["## Feeds com problema (última coleta)", ""]
        linhas += [f"- {nome}: {erro}" for nome, erro in erros.items()]
        linhas.append("")
    por_fonte = Counter(i["fonte"] for i in itens)
    linhas += ["## Matérias do dia por fonte", ""]
    linhas.append(", ".join(f"{f}: {n}" for f, n in sorted(por_fonte.items())))
    return "\n".join(linhas) + "\n"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dia", help="AAAA-MM-DD (padrão: ontem)")
    p.add_argument("--config", default=PASTA / "fontes.yaml")
    p.add_argument("--modelo", default=MODELO_PADRAO)
    p.add_argument("--entrada", help="JSON de itens já coletados")
    p.add_argument("--so-coletar", action="store_true", help="só coleta e acumula, sem relatório")
    p.add_argument("--sem-coletar", action="store_true", help="não coleta, usa só o acumulado")
    p.add_argument("--dados", default=PASTA / "dados", help="pasta do acumulado por dia")
    p.add_argument("--saida", default=PASTA / "saida")
    args = p.parse_args()

    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    regras = config["regras"]
    fuso = ZoneInfo(regras.get("fuso", "America/Sao_Paulo"))
    dia = date.fromisoformat(args.dia) if args.dia else datetime.now(fuso).date() - timedelta(days=1)
    dados = Path(args.dados)

    erros: dict[str, str] = {}
    if not args.entrada and not args.sem_coletar:
        print(f"Coletando {len(config['fontes'])} fontes (RSS e sitemaps)...")
        coletados, erros = coletar(config["fontes"], fuso, dia)
        novos = acumular(coletados, dados)
        resumo = ", ".join(f"{d}: +{n}" for d, n in novos.items()) or "nada novo"
        print(f"{len(coletados)} itens lidos ({resumo}); {len(erros)} feeds com problema.")
        for nome, erro in erros.items():
            print(f"  {nome}: {erro}")
    if args.so_coletar:
        return

    if args.entrada:
        itens = json.loads(Path(args.entrada).read_text(encoding="utf-8"))
    else:
        itens = itens_do_dia(dados, dia)
    print(f"{len(itens)} matérias de {dia}.")
    if not itens:
        raise SystemExit(f"Nada acumulado para {dia}. Rode sem --sem-coletar para coletar antes.")

    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)

    # Matérias de sitemap vêm sem resumo: busca a descrição antes de agrupar.
    enriquecer(itens, dados / f"{dia}-textos.json")

    grupos = agrupar(itens, regras.get("similaridade_minima", 0.55), args.modelo)
    avaliados = selecionar(grupos, regras)
    aprovados = [a for a in avaliados if a["aprovado"]]
    print(f"{len(grupos)} grupos; {len(aprovados)} passaram nas regras.")

    (saida / f"{dia}-grupos.json").write_text(
        json.dumps({"dia": str(dia), "grupos": aprovados}, ensure_ascii=False, indent=1), encoding="utf-8")
    (saida / f"{dia}.md").write_text(relatorio_md(dia, avaliados, erros, regras, itens), encoding="utf-8")
    print(f"Relatório: {saida / f'{dia}.md'}")


if __name__ == "__main__":
    main()
