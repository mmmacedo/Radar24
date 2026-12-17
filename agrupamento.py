"""Agrupa matérias sobre o mesmo fato e aplica as regras de repercussão."""
from __future__ import annotations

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
    grupos: dict[int, list[dict]] = {}
    for item, rotulo in zip(itens, rotulos):
        grupos.setdefault(int(rotulo), []).append(item)
    return list(grupos.values())


def avaliar(grupo: list[dict], regras: dict) -> dict:
    """Mede a repercussão de um grupo e decide se ele entra."""
    noticias = [i for i in grupo if i["tipo"] != "checagem"]
    checagens = [i for i in grupo if i["tipo"] == "checagem"]
    veiculos = {i["grupo"] for i in noticias}
    paises = sorted({i["pais"] for i in noticias})
    categoria = "nacional" if paises == ["BR"] else "internacional"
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
        "paises": paises,
        "comparar_paises": comparar,
        "tem_checagem": bool(checagens),  # o passo 3 (IA) decide se confirma ou desmente
        "titulo_representativo": _titulo_central(noticias or grupo),
        "materias": sorted(grupo, key=lambda i: (i["pais"], i["fonte"])),
    }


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
