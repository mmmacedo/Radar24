# Notícias de ontem

Coleta os feeds RSS de `fontes.yaml`, agrupa as matérias que falam do mesmo fato
(mesmo em idiomas diferentes) e gera um relatório só com o que foi repercutido.

## Instalar (uma vez)

    python -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt

Na primeira execução o modelo multilíngue (~470 MB) é baixado automaticamente.

## Usar

    python checar_feeds.py           # testa se os feeds respondem
    python rodar.py                  # processa o dia anterior
    python rodar.py --dia 2026-12-16 # um dia específico

O resultado vai para `saida/`:
- `AAAA-MM-DD.md`: relatório para leitura (aprovados, quase aprovados, feeds com erro)
- `AAAA-MM-DD-grupos.json`: grupos aprovados, entrada do passo 3 (curadoria com IA)
- `AAAA-MM-DD-itens.json`: tudo o que foi coletado (para reprocessar com `--entrada`)

## Ajustes

Em `fontes.yaml`, seção `regras`:
- `similaridade_minima`: se assuntos diferentes estiverem caindo no mesmo grupo, aumente
  (ex.: 0.65); se o mesmo fato estiver se dividindo em vários grupos, diminua (ex.: 0.45).
- `min_veiculos`, `min_paises`, `limite_diario`: as regras de corte.

Os feeds RSS só mostram as matérias mais recentes. Rode o script de manhã cedo,
todo dia, para não perder matérias do dia anterior.
