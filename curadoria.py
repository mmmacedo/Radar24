"""Passo 3: curadoria e resumo com uma LLM local (LM Studio, Ollama etc.).

Lê saida/AAAA-MM-DD-grupos.json (gerado por rodar.py) e manda cada grupo, um por
vez, para o modelo local. O modelo dá uma nota de relevância, diz se é
sensacionalista ou desmentido e escreve título e resumo neutros. O código então
escolhe as melhores notas até o limite diário. Os links sempre vêm das matérias
coletadas, nunca do modelo. Nada sai do seu computador.

Uso:
    python curadoria.py                    # dia anterior
    python curadoria.py --dia 2026-12-16

Configuração em fontes.yaml, seção `llm`: endereço do servidor e, opcionalmente,
o comando que liga o servidor (llama.cpp). Se o servidor não estiver no ar e houver
`iniciar`, o script liga o servidor, faz a curadoria e desliga no fim.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import unicodedata
import subprocess
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, Field, ValidationError

from agrupamento import avaliar as avaliar_regras

PASTA = Path(__file__).resolve().parent
LLM_PADRAO = {"url": "http://127.0.0.1:8131/v1", "modelo": "", "temperatura": 0.2, "timeout": 600,
              "iniciar": None, "espera_inicio": 180, "tentativas": 3, "max_tokens": 1500}
# Só os grupos mais repercutidos de cada categoria vão para a LLM (o resto quase
# nunca entraria nos 5 do dia e deixaria a curadoria lenta). Ajuste em regras.curadoria_max_grupos.
MAX_GRUPOS_PADRAO = 20
# Penalidade na nota quando o modelo acha o grupo sensacionalista (em vez de descartar).
PENALIDADE_SENSACIONALISMO = 3

INSTRUCOES = """Você é o editor do "Notícias de ontem", um resumo diário em português do Brasil \
com só os fatos importantes do dia anterior, já repercutidos por vários veículos.

Você recebe UM grupo de matérias de veículos diferentes sobre o mesmo assunto, com título e, \
quando houver, a descrição da matéria. O agrupamento é automático e às vezes mistura assuntos. \
Responda só com JSON:
- "fato": uma frase dizendo qual é o fato principal do grupo: o que aparece em mais veículos \
diferentes. Um tema em comum (saúde, economia, crime) não basta: é um acontecimento específico. Dois acontecimentos independentes nunca viram um fato só, \
mesmo que falem do mesmo assunto: não junte os dois com "e" ou "enquanto". Se houver mais de um, \
escolha o que aparece em mais veículos e ignore o resto. Exemplo: "campanha de vacinação contra a \
gripe começa" e "estudo testa remédio contra Alzheimer" são dois fatos, embora ambos sejam de saúde.
- "materias_do_fato": os números (campo "numero") de TODAS as matérias que tratam desse fato, em \
qualquer idioma, incluindo reações, análises e checagens sobre ele. Deixe de fora as de outro \
acontecimento, mesmo com tema parecido ou de outro país. Confira uma por uma: se a matéria \
existiria mesmo sem o fato ter acontecido, ela fica de fora. Todos os outros campos usam só essas matérias.
- "sobre_o_brasil": true se o fato aconteceu no Brasil ou trata de governo, política, economia \
ou sociedade brasileira; false se aconteceu em outro país, mesmo que jornais brasileiros tenham noticiado.
- "relevancia": nota de 0 a 10 para o impacto real na vida das pessoas e o interesse público. \
Use a escala inteira: 10 é raro (guerra, eleição, catástrofe com muitas mortes); 9 para \
decisões que mudam a vida de milhões de pessoas; 7-8 para fatos políticos ou econômicos importantes; \
5-6 para fatos regionais ou de interesse limitado; acidentes locais e serviços (calendários, \
atendimentos) ficam em 3-4; fofoca, celebridades, curiosidades, esportes sem impacto e opinião ficam abaixo de 4.
- "sensacionalista": true só se as matérias exagerarem ou não houver fato novo. \
Um assunto polêmico, um conflito político ou uma palavra forte num título NÃO tornam o fato sensacionalista.
- "desmentido": true só se uma matéria de tipo "checagem" disser que o fato é falso.
- "motivo": uma frase explicando a nota.
- "titulo": título claro e neutro, em português do Brasil.
- "resumo": 2 a 4 frases em português do Brasil, só com o que as matérias afirmam. \
Copie nomes, cargos, números e placares exatamente como aparecem; se as matérias divergirem \
num número, use o da maioria ou omita. Não diga quais veículos publicaram, não use frases \
como "as agências confirmam" e não acrescente contexto que não esteja nas matérias. \
Resuma só o que está em "fato" e ignore as matérias fora de "materias_do_fato". \
Escreva tudo em português do Brasil: traduza citações e expressões em inglês, espanhol ou \
francês, e use termos brasileiros (cúpula, não cimeira). Não use palavras estrangeiras.
- "por_pais": se "comparar_paises" for true, até {max_paises} entradas, priorizando os países \
diretamente envolvidos, com uma frase sobre o que os veículos daquele país destacaram. \
Se a fonte for estatal, diga que é a versão oficial do governo. Caso contrário, lista vazia.
Não invente fatos, números, nomes nem fontes."""


class Pais(BaseModel):
    pais: str
    como_retratou: str


class Avaliacao(BaseModel):
    # Vêm primeiro de propósito: o modelo decide o fato antes de dar nota e resumir.
    fato: str
    materias_do_fato: list[int]
    sobre_o_brasil: bool
    relevancia: int = Field(ge=0, le=10)
    sensacionalista: bool
    desmentido: bool
    motivo: str
    titulo: str
    resumo: str
    por_pais: list[Pais] = Field(default_factory=list)
    # Preenchido pelo código, não pelo modelo: itens sem respaldo nas matérias.
    conferir: list[str] = Field(default_factory=list)


def _esquema_para_o_modelo() -> dict:
    esquema = Avaliacao.model_json_schema()
    esquema["properties"].pop("conferir", None)  # preenchido pelo código
    return esquema


_ESQUEMA = _esquema_para_o_modelo()


def _chamar(llm: dict, sistema: str, conteudo: str) -> str:
    mensagens = [{"role": "system", "content": sistema}, {"role": "user", "content": conteudo}]
    corpo = {
        "messages": mensagens,
        "temperature": llm["temperatura"],
        "max_tokens": llm["max_tokens"],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "avaliacao", "strict": True, "schema": _ESQUEMA},
        },
    }
    if llm["modelo"]:
        corpo["model"] = llm["modelo"]
    pedido = urllib.request.Request(
        llm["url"].rstrip("/") + "/chat/completions",
        data=json.dumps(corpo).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(pedido, timeout=llm["timeout"]) as resposta:
        dados = json.loads(resposta.read().decode("utf-8"))
    return dados["choices"][0]["message"]["content"]


def _no_ar(llm: dict) -> bool:
    try:
        with urllib.request.urlopen(llm["url"].rstrip("/") + "/models", timeout=5):
            return True
    except (urllib.error.URLError, OSError):
        return False


def ligar_servidor(llm: dict) -> subprocess.Popen | None:
    """Liga o servidor local se ele não estiver no ar e houver `iniciar` na configuração."""
    if _no_ar(llm):
        return None
    if not llm.get("iniciar"):
        raise SystemExit(f"A LLM local não responde em {llm['url']}. Ligue o servidor ou "
                         "preencha `llm.iniciar` em fontes.yaml.")
    comando = [os.path.expandvars(str(parte)) for parte in llm["iniciar"]]
    print(f"Ligando o servidor local: {comando[0]}")
    processo = subprocess.Popen(comando, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    limite = time.time() + llm["espera_inicio"]
    while time.time() < limite:
        if processo.poll() is not None:
            raise SystemExit("O servidor local fechou logo ao iniciar. Confira `llm.iniciar` em fontes.yaml.")
        if _no_ar(llm):
            return processo
        time.sleep(3)
    processo.terminate()
    raise SystemExit(f"O servidor local não respondeu em {llm['espera_inicio']} s.")


def _entrada(grupo: dict) -> str:
    return json.dumps({
        "comparar_paises": grupo["comparar_paises"],
        "paises": grupo["paises"],
        "materias": [
            {"numero": n, **{k: m[k] for k in ("fonte", "pais", "tipo", "estatal", "titulo", "resumo")}}
            for n, m in enumerate(grupo["materias"], 1)
        ],
    }, ensure_ascii=False)


def _materias_do_fato(av: Avaliacao, grupo: dict) -> list[dict]:
    """As matérias que o modelo marcou como sendo do fato resumido (ignora números que não existem)."""
    marcadas = set(av.materias_do_fato)
    return [m for n, m in enumerate(grupo["materias"], 1) if n in marcadas]


def _simples(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", sem_acento)


_NUMERO = re.compile(r"\d+(?:[.,]\d+)*")
_INSTITUCIONAIS = set("""supremo tribunal federal superior eleitoral estados unidos uniao europeia
organizacao mundial comercio casa branca departamento justica ministerio ministros ministro secretario
poder executivo legislativo judiciario camara senado congresso nacional conselho banco central sao paulo
rio janeiro minas gerais corte penal internacional nacoes unidas otan governo federal policia""".split())
_NOME = re.compile(r"\b[A-ZÀ-Ý][\wÀ-ÿ]+(?:\s+(?:d[aeo]s?\s+)?[A-ZÀ-Ý][\wÀ-ÿ]+)+")


def _sem_lastro(av: Avaliacao, materias: list[dict]) -> list[str]:
    """Números e nomes próprios do resumo que não aparecem em nenhuma das matérias do fato.
    Pega invenções como trocar Fux por Moraes. Não confere a moeda nem o contexto."""
    fonte = " ".join(f"{m['titulo']} {m.get('resumo', '')}" for m in materias)
    fonte_simples = f" {_simples(fonte)} "
    numeros_fonte = {re.sub(r"[.,]", "", n) for n in _NUMERO.findall(fonte)}
    texto = f"{av.titulo}. {av.resumo}"
    faltando = []
    for numero in _NUMERO.findall(texto):
        digitos = re.sub(r"[.,]", "", numero)
        # "11,6 mil" e "R$ 11.600" são o mesmo número: aceita se for o começo de um número da fonte.
        if len(digitos) > 1 and not any(n.startswith(digitos) for n in numeros_fonte):
            faltando.append(numero)
    for nome in _NOME.findall(texto):
        # Ignora palavras de instituições (siglas por extenso e traduções: Supremo Tribunal
        # Federal, Casa Branca...) e confere o que sobra, normalmente o nome da pessoa.
        palavras = [p for p in _simples(nome).split()
                    if len(p) > 2 and p not in ("das", "dos", "del") and p not in _INSTITUCIONAIS]
        # Basta o sobrenome (última palavra) aparecer: "Luiz Fux" confere com "Fux".
        if palavras and f" {palavras[-1]} " not in fonte_simples:
            faltando.append(nome)
    return list(dict.fromkeys(faltando))


def avaliar(grupo: dict, llm: dict, sistema: str) -> Avaliacao | None:
    entrada = _entrada(grupo)
    for tentativa in range(2):
        texto = _chamar(llm, sistema, entrada)
        try:
            av = Avaliacao.model_validate_json(texto)
        except ValidationError as erro:
            print(f"    resposta inválida (tentativa {tentativa + 1}): {erro.errors()[0]['msg']}")
            continue
        # Pedir correção ao modelo piorava textos certos; agora só marca para revisão.
        av.conferir = _sem_lastro(av, _materias_do_fato(av, grupo))
        if av.conferir:
            print(f"    conferir: {', '.join(av.conferir)}")
        return av
    return None


def _sem_repeticao(aprovadas: list[tuple[dict, Avaliacao]], limiar: float = 0.85):
    """Dois grupos sobre o mesmo fato (ex.: derrubada de vetos dividida em dois) viram um:
    fica o de nota maior. Compara os resumos escritos pela LLM com o mesmo modelo do agrupamento."""
    if len(aprovadas) < 2:
        return aprovadas, []
    from agrupamento import vetorizar
    ordem = sorted(aprovadas, key=lambda ga: (ga[1].relevancia, ga[0]["n_veiculos"]), reverse=True)
    vetores = vetorizar([f"{a.titulo}. {a.resumo}" for _, a in ordem])
    ficam, repetidas = [], []
    for n, (grupo, av) in enumerate(ordem):
        parecido = next((m for m in ficam if float(vetores[n] @ vetores[m]) >= limiar), None)
        if parecido is None:
            ficam.append(n)
        else:
            repetidas.append((grupo, ordem[parecido][1].titulo))
    return [ordem[n] for n in ficam], repetidas


def escolher_links(escolhidas: list[tuple[dict, Avaliacao]]) -> None:
    """Grava em grupo["fontes"] uma matéria por veículo: entre as do fato, a mais parecida com o
    título e o resumo finais (um veículo pode ter várias, e a primeira nem sempre é a principal)."""
    if not escolhidas:
        return
    from agrupamento import vetorizar
    listas = [[m for m in g["materias"] if m["tipo"] != "checagem" and m["link"]] for g, _ in escolhidas]
    textos = []
    for (_, av), materias in zip(escolhidas, listas):
        textos += [f"{av.titulo}. {av.resumo}"] + [f"{m['titulo']}. {m.get('resumo', '')}" for m in materias]
    vetores = vetorizar(textos)
    inicio = 0
    for (grupo, _), materias in zip(escolhidas, listas):
        resumo = vetores[inicio]
        melhor: dict[str, tuple[float, dict]] = {}
        for m, vetor in zip(materias, vetores[inicio + 1:inicio + 1 + len(materias)]):
            nota = float(vetor @ resumo)
            if m["fonte"] not in melhor or nota > melhor[m["fonte"]][0]:
                melhor[m["fonte"]] = (nota, m)
        grupo["fontes"] = [m for _, m in melhor.values()]
        inicio += 1 + len(materias)


def _chave(grupo: dict) -> str:
    links = sorted(m["link"] for m in grupo["materias"] if m["link"])
    return links[0] if links else grupo["titulo_representativo"]


def _conteudo(grupo: dict) -> list[str]:
    """Identifica as matérias do grupo, na ordem. Os números de materias_do_fato só valem para
    esta lista: se uma nova coleta mudar o grupo, a avaliação salva não serve mais."""
    return [m["link"] or m["titulo"] for m in grupo["materias"]]


def _avaliar_com_retomada(grupo: dict, llm: dict, sistema: str, servidor):
    """Avalia um grupo; se a conexão cair, religa o servidor (quando foi o script que
    ligou) e tenta de novo. Retorna (avaliação ou None, servidor)."""
    if servidor is None:
        servidor = ligar_servidor(llm)
    for tentativa in range(1, llm["tentativas"] + 1):
        try:
            return avaliar(grupo, llm, sistema), servidor
        except (urllib.error.URLError, OSError) as erro:
            print(f"    conexão com a LLM caiu ({erro}); tentativa {tentativa} de {llm['tentativas']}")
            if servidor is not None:
                servidor.terminate()
                servidor.wait(timeout=30)
                servidor = None
            time.sleep(5)
            servidor = ligar_servidor(llm)
    raise SystemExit("A LLM local caiu várias vezes seguidas. O progresso foi salvo; rode de novo para continuar.")


def relatorio_md(dia: date, escolhidas: list[tuple[dict, Avaliacao]], descartadas: list[tuple[dict, str]]) -> str:
    linhas = [f"# Notícias de ontem: {dia.strftime('%d/%m/%Y')}", ""]
    for categoria, rotulo in (("nacional", "Brasil"), ("internacional", "Mundo")):
        da_categoria = [(g, a) for g, a in escolhidas if g["categoria"] == categoria]
        if not da_categoria:
            continue
        linhas += [f"## {rotulo}", ""]
        for grupo, av in da_categoria:
            linhas += [f"### {av.titulo}", "", av.resumo, ""]
            if av.conferir:
                linhas += [f"> ⚠️ Conferir antes de publicar (não aparece nas matérias): {', '.join(av.conferir)}", ""]
            if av.por_pais:
                linhas.append("**Como cada país retratou:**")
                linhas += [f"- **{p.pais}:** {p.como_retratou}" for p in av.por_pais]
                linhas.append("")
            fontes = [f"[{m['fonte']}{' (estatal)' if m['estatal'] else ''}]({m['link']})"
                      for m in grupo["fontes"]]
            linhas += ["Fontes: " + ", ".join(fontes), ""]
    if descartadas:
        linhas += ["---", "", "## Descartados pela curadoria", ""]
        linhas += [f"- {g['titulo_representativo']}: {motivo}" for g, motivo in descartadas]
    return "\n".join(linhas) + "\n"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dia", help="AAAA-MM-DD (padrão: ontem)")
    p.add_argument("--config", default=PASTA / "fontes.yaml")
    p.add_argument("--saida", default=PASTA / "saida")
    args = p.parse_args()

    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    regras = config["regras"]
    llm = {**LLM_PADRAO, **(config.get("llm") or {})}
    fuso = ZoneInfo(regras.get("fuso", "America/Sao_Paulo"))
    dia = date.fromisoformat(args.dia) if args.dia else datetime.now(fuso).date() - timedelta(days=1)

    saida = Path(args.saida)
    arquivo = saida / f"{dia}-grupos.json"
    if not arquivo.exists():
        raise SystemExit(f"Não achei {arquivo}. Rode antes: python rodar.py --dia {dia}")
    grupos = json.loads(arquivo.read_text(encoding="utf-8"))["grupos"]
    if not grupos:
        raise SystemExit("Nenhum grupo passou nas regras neste dia; nada para curar.")

    sistema = INSTRUCOES.format(max_paises=regras["comparacao_entre_paises"]["max_paises_no_resumo"])
    nota_minima = regras.get("relevancia_minima", 5)
    max_grupos = regras.get("curadoria_max_grupos", MAX_GRUPOS_PADRAO)
    max_paises = regras["comparacao_entre_paises"]["max_paises_no_resumo"]
    # Dois "funis": os mais repercutidos na imprensa brasileira e os mais repercutidos entre
    # países. A LLM decide depois se o fato é do Brasil ou do mundo.
    min_br = regras["nacional"]["min_veiculos"]
    nacionais = sorted((g for g in grupos if g.get("n_veiculos_br", 0) >= min_br),
                       key=lambda g: (g["n_veiculos_br"], g["n_veiculos"]), reverse=True)[:max_grupos]
    mundiais = sorted((g for g in grupos if len(g["paises"]) >= regras["internacional"]["min_paises"]),
                      key=lambda g: (len(g["paises"]), g["n_veiculos"]), reverse=True)[:max_grupos]
    candidatos = list({_chave(g): g for g in nacionais + mundiais}.values())

    # Progresso salvo a cada grupo: se cair no meio, a próxima execução continua de onde parou.
    parcial = saida / f"{dia}-curadoria.json"
    feitas: dict[str, dict] = {}
    if parcial.exists():
        feitas = {r["chave"]: r for r in json.loads(parcial.read_text(encoding="utf-8"))}

    print(f"Curadoria de {len(candidatos)} de {len(grupos)} grupos em {llm['url']}"
          + (f" ({len(feitas)} já feitos antes)" if feitas else "") + "...")
    servidor = None  # ligado só quando houver grupo novo para avaliar
    aprovadas, descartadas = [], []
    try:
        for n, grupo in enumerate(candidatos, 1):
            chave = _chave(grupo)
            print(f"  [{n}/{len(candidatos)}] {grupo['titulo_representativo'][:70]}")
            if chave in feitas and feitas[chave].get("materias") == _conteudo(grupo):
                registro = feitas[chave]
                av = Avaliacao.model_validate(registro["avaliacao"]) if registro["avaliacao"] else None
            else:
                av, servidor = _avaliar_com_retomada(grupo, llm, sistema, servidor)
                feitas[chave] = {"chave": chave, "grupo": grupo["titulo_representativo"],
                                 "materias": _conteudo(grupo),
                                 "avaliacao": av.model_dump() if av else None}
                parcial.write_text(json.dumps(list(feitas.values()), ensure_ascii=False, indent=1), encoding="utf-8")
            if av is None:
                descartadas.append((grupo, "o modelo não deu uma resposta válida"))
                continue
            # Daqui em diante valem só as matérias do fato, e elas precisam passar de novo nas regras.
            tem_checagem = any(m["tipo"] == "checagem" for m in grupo["materias"])
            do_fato = _materias_do_fato(av, grupo)
            if len(do_fato) < len(grupo["materias"]):
                print(f"    {len(do_fato)} de {len(grupo['materias'])} matérias são do fato")
            recorte = avaliar_regras(do_fato, regras) if do_fato else None
            if not (av.desmentido and tem_checagem):
                if recorte is None:
                    descartadas.append((grupo, "o modelo não indicou as matérias do fato"))
                    continue
                if not recorte["aprovado"]:
                    descartadas.append((grupo, f"{recorte['motivo_descarte']} sobre o mesmo fato ({av.fato})"))
                    continue
                grupo = recorte
            paises = grupo["paises"] if grupo["comparar_paises"] else []
            av.por_pais = [p for p in av.por_pais if p.pais in paises][:max_paises]
            grupo["categoria"] = "nacional" if av.sobre_o_brasil else "internacional"
            if av.sensacionalista:
                av.relevancia = max(0, av.relevancia - PENALIDADE_SENSACIONALISMO)
            if av.desmentido and tem_checagem:
                descartadas.append((grupo, f"desmentido por checagem. {av.motivo}"))
            elif av.relevancia < nota_minima:
                marca = " (marcado como sensacionalista)" if av.sensacionalista else ""
                descartadas.append((grupo, f"nota {av.relevancia}{marca}. {av.motivo}"))
            else:
                aprovadas.append((grupo, av))
    finally:
        if servidor is not None:
            servidor.terminate()

    aprovadas, repetidas = _sem_repeticao(aprovadas)
    descartadas += [(g, f"mesmo fato que \"{outra}\"") for g, outra in repetidas]
    escolhidas = []
    for categoria, plural in (("nacional", "nacionais"), ("internacional", "internacionais")):
        da_categoria = [(g, a) for g, a in aprovadas if g["categoria"] == categoria]
        da_categoria.sort(key=lambda ga: (ga[1].relevancia, ga[0]["n_veiculos"], len(ga[0]["paises"])), reverse=True)
        limite = regras["limite_diario"][plural]
        escolhidas += da_categoria[:limite]
        descartadas += [(g, f"nota {a.relevancia}, ficou fora do limite de {limite}") for g, a in da_categoria[limite:]]

    escolher_links(escolhidas)
    destino = saida / f"{dia}-final.md"
    destino.write_text(relatorio_md(dia, escolhidas, descartadas), encoding="utf-8")
    print(f"{len(escolhidas)} notícias escolhidas, {len(descartadas)} descartadas.")
    print(f"Resultado: {destino}")


if __name__ == "__main__":
    main()
