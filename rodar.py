"""Notícias de ontem: coleta os feeds, agrupa por fato e gera um relatório.

Uso:
    python rodar.py                    # dia anterior
    python rodar.py --dia 2026-12-16   # um dia específico
    python rodar.py --modelo simples   # sem baixar modelo de IA (só para testes)
    python rodar.py --entrada itens.json  # pula a coleta e usa itens já salvos
"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from agrupamento import MODELO_PADRAO, agrupar, selecionar
from coleta import coletar

PASTA = Path(__file__).resolve().parent


def relatorio_md(dia: date, avaliados: list[dict], erros: dict, regras: dict) -> str:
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
        linhas += ["## Feeds com problema", ""]
        linhas += [f"- {nome}: {erro}" for nome, erro in erros.items()]
    return "\n".join(linhas)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dia", help="AAAA-MM-DD (padrão: ontem)")
    p.add_argument("--config", default=PASTA / "fontes.yaml")
    p.add_argument("--modelo", default=MODELO_PADRAO)
    p.add_argument("--entrada", help="JSON de itens já coletados")
    p.add_argument("--saida", default=PASTA / "saida")
    args = p.parse_args()

    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    regras = config["regras"]
    fuso = ZoneInfo(regras.get("fuso", "America/Sao_Paulo"))
    dia = date.fromisoformat(args.dia) if args.dia else datetime.now(fuso).date() - timedelta(days=1)

    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)

    if args.entrada:
        itens, erros = json.loads(Path(args.entrada).read_text(encoding="utf-8")), {}
    else:
        print(f"Coletando {len(config['fontes'])} feeds para {dia}...")
        itens, erros = coletar(config["fontes"], dia, fuso)
        (saida / f"{dia}-itens.json").write_text(json.dumps(itens, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(itens)} matérias do dia; {len(erros)} feeds com problema.")

    grupos = agrupar(itens, regras.get("similaridade_minima", 0.55), args.modelo)
    avaliados = selecionar(grupos, regras)
    aprovados = [a for a in avaliados if a["aprovado"]]
    print(f"{len(grupos)} grupos; {len(aprovados)} passaram nas regras.")

    (saida / f"{dia}-grupos.json").write_text(
        json.dumps({"dia": str(dia), "grupos": aprovados}, ensure_ascii=False, indent=1), encoding="utf-8")
    (saida / f"{dia}.md").write_text(relatorio_md(dia, avaliados, erros, regras), encoding="utf-8")
    print(f"Relatório: {saida / f'{dia}.md'}")


if __name__ == "__main__":
    main()
