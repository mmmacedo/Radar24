# Notícias de ontem

Coleta os feeds RSS de `fontes.yaml`, agrupa as matérias que falam do mesmo fato
(mesmo em idiomas diferentes) e gera um relatório só com o que foi repercutido.

## Instalar (uma vez)

    python -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt

Na primeira execução o modelo multilíngue (~470 MB) é baixado automaticamente.

## Usar

A coleta roda uma vez por dia, à meia-noite. Os feeds RSS só mostram as últimas horas
(o G1 cobre cerca de 2), então para as fontes que têm, o script também lê o
**sitemap de notícias** (lista que os jornais publicam para o Google com as matérias
das últimas 48 horas). Fontes só com RSS podem perder matérias da manhã.

    python checar_feeds.py              # testa se os feeds respondem
    python rodar.py                     # coleta e gera o relatório de ontem
    python rodar.py --dia 2026-12-16    # relatório de um dia já coletado
    python curadoria.py                 # passo 3: a LLM local escolhe e resume as notícias

No Windows, `diario.bat` faz tudo isso com o `.venv`. Para agendar à meia-noite
(rode no PowerShell):

    schtasks /Create /TN "Radar24 diario" /SC DAILY /ST 00:05 /TR "D:\Programacao\Radar24\diario.bat" /F

Para remover: `schtasks /Delete /TN "Radar24 diario" /F`. O computador precisa estar
ligado nesse horário. O registro de cada execução fica em `diario.log`.

O resultado vai para `saida/`:
- `AAAA-MM-DD.md`: relatório para leitura (aprovados, quase aprovados, feeds com erro,
  matérias por fonte)
- `AAAA-MM-DD-grupos.json`: grupos aprovados, entrada do passo 3
- `AAAA-MM-DD-final.md`: as notícias escolhidas pela IA, com resumo neutro, "como cada país
  retratou" e links das fontes (gerado por `curadoria.py`)

## Curadoria com IA (passo 3)

`curadoria.py` usa uma LLM instalada no seu computador (LM Studio, Ollama ou outro
servidor compatível com a API da OpenAI). Nada sai do seu PC e não há custo por uso.
Antes de rodar, abra o LM Studio, carregue o modelo e ligue o servidor local
(aba Developer > Start Server). O endereço e o nome do modelo ficam em `fontes.yaml`,
seção `llm`.

O modelo avalia cada grupo separadamente (nota de relevância de 0 a 10, se é
sensacionalista ou desmentido, se o fato é do Brasil, título e resumo neutros). Grupos com
nota abaixo de `relevancia_minima` saem, e os de nota mais alta entram até o limite diário.
O código confere se cada nome e número do resumo aparece nas matérias; o que não aparecer
sai marcado com ⚠️ "Conferir" no `final.md`.
Modelos locais pequenos ainda erram: revise o `final.md` antes de publicar.

## Ajustes

Em `fontes.yaml`, seção `regras`:
- `relevancia_minima` (0 a 10): nota mínima que a LLM precisa dar para a notícia entrar.
- `curadoria_max_grupos` (padrão 20): quantos grupos de cada categoria, os mais repercutidos,
  vão para a LLM. Se a curadoria cair no meio, rode de novo: ela continua de onde parou.
- `similaridade_minima`: se assuntos diferentes estiverem caindo no mesmo grupo, aumente
  (ex.: 0.65); se o mesmo fato estiver se dividindo em vários grupos, diminua (ex.: 0.45).
- `min_veiculos`, `min_paises`, `limite_diario`: as regras de corte.

Em cada fonte, `sitemap` aceita um endereço ou uma lista; `{dia:%Y/%m/%d}` no endereço
vira a data do dia coletado. `sitemap_filtro` guarda só os links que contêm aquele trecho.
