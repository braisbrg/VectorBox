"""Orthogonal bipolar mood axes (`gravedad`, `humanidad`) and quadrant filters. Mood filters, never scores."""
from typing import Dict, List, Sequence

# Anisotropy centering alpha (matches group fusion).
CENTERING_ALPHA = 0.5

# Grupos de anclas. Un grupo NO es un eje: son las piezas con las que se montan
# los dos. Cada película tiene que existir en el catálogo por título exacto.
ANCHOR_GROUPS: Dict[str, List[str]] = {
    "tenso": ["Uncut Gems", "Sicario", "No Country for Old Men", "Whiplash",
              "Prisoners", "Good Time", "Nightcrawler", "The Wages of Fear"],
    "oscuro": ["Se7en", "Requiem for a Dream", "Come and See", "Funny Games",
               "Threads", "Angst"],
    "misterioso": ["Zodiac", "The Third Man", "Chinatown", "Memento",
                   "The Prestige", "Knives Out"],
    "reflexivo": ["Solaris", "2001: A Space Odyssey", "Paterson", "The Tree of Life",
                  "Stalker", "Wings of Desire"],
    "divertido": ["Airplane!", "The Big Lebowski", "Dumb and Dumber", "Hot Fuzz",
                  "Monty Python and the Holy Grail", "Superbad"],
    "aventurero": ["Raiders of the Lost Ark", "The Goonies", "Jurassic Park",
                   "Indiana Jones and the Last Crusade", "The Mummy",
                   "Pirates of the Caribbean: The Curse of the Black Pearl"],
    "triste": ["Manchester by the Sea", "Grave of the Fireflies", "Blue Valentine",
               "Amour", "Tokyo Story", "Past Lives"],
    "romantico": ["Before Sunrise", "Casablanca", "In the Mood for Love",
                  "Notting Hill", "Titanic", "La La Land"],
    "relajante": ["My Neighbor Totoro", "Perfect Days", "Kiki's Delivery Service",
                  "Chef", "Julie & Julia", "Babe"],
    "extrano": ["Eraserhead", "Mulholland Drive", "Holy Motors", "Naked Lunch",
                "The Lobster", "Being John Malkovich"],
    "estilizado": ["A Clockwork Orange", "American Psycho", "Pulp Fiction",
                   "Fight Club", "Drive", "The Wolf of Wall Street"],
}

# Los dos ejes, con los grupos que cargaban |>=0.30| en cada componente del PCA.
# El nombre de la columna es el de la clave.
AXES: Dict[str, Dict[str, Sequence[str]]] = {
    # 43% de la varianza. Lo pesado y serio frente al entretenimiento ligero.
    "gravedad": {
        "pos": ["oscuro", "misterioso", "tenso", "reflexivo"],
        "neg": ["divertido", "aventurero"],
    },
    # 29%. Calidez humana sincera frente a frialdad estilizada / extravagancia.
    "humanidad": {
        "pos": ["triste", "romantico", "relajante"],
        "neg": ["extrano", "estilizado"],
    },
}

# Dead band 40-60 leaves neutral middle films out of all quadrants.
HI, LO = 60.0, 40.0

POPCORN_MIN_VOTES = 2_500   # TMDB vote_count threshold separating mainstream popcorn from deep_cut
COMFORTING_MIN_VBS = 55.0
COMFORTING_MIN_HUMANIDAD = 70.0
DEEP_CUT_MIN_VBS = 75.0

# Separate payload keys (`mood_min_votes` etc.) keep source mood gates distinct from output rail sliders.
QUADRANTS: Dict[str, Dict[str, float]] = {
    "moving":     {"mood_gravedad_min": HI, "mood_humanidad_min": HI},
    "dark":       {"mood_gravedad_min": HI, "mood_humanidad_max": LO},
    "comforting": {"mood_gravedad_max": LO, "mood_humanidad_min": COMFORTING_MIN_HUMANIDAD,
                   "mood_min_vbs": COMFORTING_MIN_VBS},
    "popcorn":    {"mood_gravedad_max": LO, "mood_humanidad_max": LO,
                   "mood_min_votes": POPCORN_MIN_VOTES},
    "deep_cut":   {"mood_gravedad_max": LO, "mood_humanidad_max": LO,
                   "mood_max_votes": POPCORN_MIN_VOTES,
                   "mood_min_vbs": DEEP_CUT_MIN_VBS},
}


def unit(v):
    """L2 por filas. numpy se importa dentro para que este módulo lo pueda leer
    quien sólo quiera las anclas (routers, tests de contrato) sin cargar numpy."""
    import numpy as np
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)


def center(vectors, alpha: float = CENTERING_ALPHA):
    """Resta alpha·centroide global y renormaliza. Sin esto no hay nada que medir."""
    import numpy as np
    X = unit(np.asarray(vectors, dtype=np.float32))
    return unit(X - alpha * unit(X.mean(axis=0, keepdims=True)))


def axis_directions(group_vectors: Dict[str, "object"]) -> Dict[str, "object"]:
    """{eje: dirección unitaria} a partir de {grupo: vector medio ya centrado}.

    Un eje es polo+ menos polo−; un grupo que falte se omite del polo, y si un
    polo se queda vacío el eje entero no se emite — mejor sin eje que con un eje
    que en realidad mide media cosa.
    """
    import numpy as np
    out = {}
    for axis, poles in AXES.items():
        pos = [group_vectors[g] for g in poles["pos"] if g in group_vectors]
        neg = [group_vectors[g] for g in poles["neg"] if g in group_vectors]
        if not pos or not neg:
            continue
        out[axis] = unit(np.mean(pos, axis=0) - np.mean(neg, axis=0))
    return out


def to_percentile(scores):
    """Coseno crudo -> 0-100 por rango percentil dentro del catálogo.

    Misma escala que `vectorbox_score`, para que un filtro de rango en Qdrant se
    escriba igual y el slider de la UI se lea igual. El coseno crudo vive en un
    ~[-0.6, 0.6] que no significa nada para nadie; el percentil sí ("esta película
    está en el 10% más denso").
    """
    import numpy as np
    s = np.asarray(scores, dtype=np.float64)
    order = s.argsort()
    ranks = np.empty(len(s), dtype=np.float64)
    ranks[order] = np.arange(len(s), dtype=np.float64)
    return np.round(100.0 * ranks / max(len(s) - 1, 1), 1)
