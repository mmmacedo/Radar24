"""Agrupa matérias sobre o mesmo fato e aplica as regras de repercussão."""
from __future__ import annotations

import re
import unicodedata

import numpy as np
from sklearn.cluster import AgglomerativeClustering

MODELO_PADRAO = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


def vetorizar(textos: list[str], modelo: str = MODELO_PADRAO) -> np.ndarray:
    """Vetores normalizados. Usa um modelo multilíngue, então 'cúpula do G20' e
    'G20 summit' ficam próximos. modelo='simples' usa n-gramas de letras
    (sem download, bom para testes, fraco entre idiomas)."""
    if modelo == "simples":
        from sklearn.feature_extraction.text import TfidfVectorizer
        matriz = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5)).fit_transform(textos)
        return matriz.toarray()
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(modelo).encode(textos, normalize_embeddings=True, show_progress_bar=False)


def agrupar(itens: list[dict], similaridade_minima: float, modelo: str = MODELO_PADRAO) -> list[list[dict]]:
    if len(itens) < 2:
        return [[i] for i in itens]
    textos = [f"{i['titulo']}. {i['resumo']}" for i in itens]
    vetores = vetorizar(textos, modelo)
    rotulos = AgglomerativeClustering(
        n_clusters=None,
        metric="cosine",
        linkage="average",
        distance_threshold=1 - similaridade_minima,
    ).fit_predict(vetores)
    indices: dict[int, list[int]] = {}
    for n, rotulo in enumerate(rotulos):
        indices.setdefault(int(rotulo), []).append(n)
    return [[itens[n] for n in grupo] for grupo in _podar(indices.values(), vetores, similaridade_minima)]


def _podar(grupos, vetores: np.ndarray, similaridade_minima: float) -> list[list[int]]:
    """Tira de cada grupo as matérias que destoam do centro do grupo.
    O agrupamento por média às vezes junta assuntos diferentes em grupos grandes
    (ex.: um acidente na Dutra com uma receita). Quem sai vira grupo de uma matéria só."""
    vetores = np.asarray(vetores, dtype=float)
    normas = np.linalg.norm(vetores, axis=1, keepdims=True)
    vetores = vetores / np.where(normas == 0, 1, normas)
    resultado = []
    for grupo in grupos:
        grupo = list(grupo)
        while len(grupo) > 2:
            centro = vetores[grupo].mean(axis=0)
            centro /= np.linalg.norm(centro) or 1
            similaridades = vetores[grupo] @ centro
            pior = int(np.argmin(similaridades))
            if similaridades[pior] >= similaridade_minima:
                break
            resultado.append([grupo.pop(pior)])
        resultado.append(grupo)
    return resultado


def avaliar(grupo: list[dict], regras: dict) -> dict:
    """Mede a repercussão de um grupo e decide se ele entra."""
    noticias = [i for i in grupo if i["tipo"] != "checagem"]
    checagens = [i for i in grupo if i["tipo"] == "checagem"]
    veiculos = _veiculos_independentes(noticias)
    paises = sorted({i["pais"] for i in noticias})
    # Nacional quando a maioria dos veículos é brasileira (um show em Fortaleza citado
    # por um jornal argentino continua nacional).
    brasileiros = len({i["grupo"] for i in noticias if i["pais"] == "BR"})
    estrangeiros = len({i["grupo"] for i in noticias if i["pais"] != "BR"})
    categoria = "nacional" if brasileiros > estrangeiros else "internacional"
    regra = regras[categoria]

    motivo = None
    if len(veiculos) < regra["min_veiculos"]:
        motivo = f"só {len(veiculos)} veículo(s)"
    elif categoria == "internacional" and len(paises) < regra.get("min_paises", 1):
        motivo = f"só {len(paises)} país(es)"

    comparar = len(paises) >= regras["comparacao_entre_paises"]["ativar_quando_paises"]
    return {
        "categoria": categoria,
        "aprovado": motivo is None,
        "motivo_descarte": motivo,
        "n_veiculos": len(veiculos),
        "n_veiculos_br": len({v for v in veiculos if any(i["grupo"] == v and i["pais"] == "BR" for i in noticias)}),
        "paises": paises,
        "comparar_paises": comparar,
        "tem_checagem": bool(checagens),  # o passo 3 (IA) decide se confirma ou desmente
        "titulo_representativo": _titulo_central(noticias or grupo),
        "materias": sorted(grupo, key=lambda i: (i["pais"], i["fonte"])),
    }


def _normalizar(titulo: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", titulo.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", sem_acento).strip()


def _veiculos_independentes(noticias: list[dict]) -> set[str]:
    """Veículos do mesmo grupo contam como um. Um texto republicado com o mesmo título
    em outro veículo (ex.: matéria da BBC Brasil na Folha e no G1) também conta como um."""
    dono_do_titulo: dict[str, str] = {}
    veiculos = set()
    for item in sorted(noticias, key=lambda i: i["publicado"]):
        titulo = _normalizar(item["titulo"])
        dono = dono_do_titulo.setdefault(titulo, item["grupo"]) if titulo else item["grupo"]
        veiculos.add(dono)
    return veiculos


def _titulo_central(itens: list[dict]) -> str:
    # Prefere um título em português, senão o primeiro.
    for item in itens:
        if item["idioma"] == "pt":
            return item["titulo"]
    return itens[0]["titulo"]


def selecionar(grupos: list[list[dict]], regras: dict) -> list[dict]:
    """Avalia todos os grupos e ordena por repercussão (países, depois veículos)."""
    avaliados = [avaliar(g, regras) for g in grupos]
    avaliados.sort(key=lambda a: (len(a["paises"]), a["n_veiculos"]), reverse=True)
    return avaliados
