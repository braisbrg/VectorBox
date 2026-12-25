"""Reads a Magic Box request with rules, in Spanish and English: no model, no database, no quota.

The model answers 100 requests a day for the whole site (Groq, December 2026), and it invents filters nobody asked
for. So the rules go first and they rule: what a phrase says about countries, years, people, platforms or running time
comes from here only, and the model is left with what they do not understand, the plot (`Phrase.rest`).

Each rule takes the words it understood out of the text, so no word counts twice and the leftovers are known.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Collection, Dict, List, Mapping, Optional, Tuple

from services.mood_axes import HI, LO, QUADRANTS
from services.phrase_words import (
    ALSO_EXCLUDES, ANYONE, AWARD_FILMS, AWARD_FOR, AWARDS, AWARDS_AFTER_A_CUE, COUNTRIES, FACT_WORDS, FILLER, GENRES, LANGUAGES, LANGUAGES_THAT_ARE_A_CINEMA, MOVEMENTS, PLACES,
    PROVIDERS, PROVIDERS_AFTER_A_CUE, SETTING_PERIODS, STUDIOS, STUDIOS_AFTER_A_CUE, TAGS_ES, THEMES, TOP_PRIZE, UNKNOWN_AWARDS, UNKNOWN_PLATFORMS,
)

GOOD_MIN_VBS = 75
CLASSIC_YEAR_MAX = 1985
MODERN_YEAR_MIN = 2000
RECENT_YEARS = 5
SHORT_MAX_MINUTES = 90
SHORT_STRETCHED_MINUTES = 105  # when next to nothing of the theme is that short: "cine quinqui español antiguo" starts at 95
SHORT_FILM_MINUTES = 40  # below this it is a "cortometraje", and whoever asks for "una corta" wants a film
LONG_MIN_MINUTES = 150
YEAR_STEP = 5
MOOD_STEP = 20  # percentile points between a film and "the same but sadder"


@dataclass(frozen=True)
class Known:
    """What the catalogue knows by name (`phrase_lexicon` builds it): without it only the word tables apply."""
    people: Mapping[str, Tuple[str, Dict[str, int]]] = field(default_factory=dict)  # folded name -> (name, {role: films})
    # Folded surname -> folded name, when it can only be one. "writer:kaufman" is who it is among writers.
    surnames: Mapping[str, str] = field(default_factory=dict)
    common_words: frozenset = frozenset()
    tags: Mapping[str, str] = field(default_factory=dict)  # folded tag -> tag
    companies: Mapping[str, str] = field(default_factory=dict)  # folded name -> name


@dataclass
class Phrase:
    fields: dict  # MovieSearchIntent fields the phrase states
    tags: List[str]  # catalogue tags it names
    rest: List[str]  # words no rule understood
    subject: str  # the request without its facts, to search by meaning
    asked: str = ""  # what comes before "como X"
    like: Optional[str] = None  # "como X": X as typed, folded
    change: Optional[str] = None  # what is asked to be different from X
    compare: Dict[str, int] = field(default_factory=dict)  # against X: {"gravedad": 1, "runtime": -1, "year": 1}
    labels: Dict[str, str] = field(default_factory=dict)  # tag -> the words it was asked with, to show the reader their own
    stranger: bool = False  # a word left over that the catalogue never uses: a name or a typo, not a plot

    @property
    def understood(self) -> bool:
        return not self.rest and self.like is None and bool(self.fields or self.tags)

    @property
    def enough(self) -> bool:
        """With its theme known, one plain word more is no reason to ask the model: it is searched by meaning."""
        return self.understood or bool(self.tags) and len(self.rest) == 1 and not self.stranger and self.like is None


def fold(text: str) -> str:
    """Lower case, no accents, commas kept as the pauses they are."""
    s = "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c)).lower()
    s = re.sub(r"(?<=\d)[.,](?=\d)", "§", s)
    s = re.sub(r"(?<=[a-z])\+", " plus", s)  # Disney+
    s = re.sub(r"[,;:.()¿?¡!\n]+", " , ", s)
    s = re.sub(r"[^a-z0-9,§+]+", " ", s).replace("§", ".")
    s = re.sub(r"\b((?:19|20)?\d0) s\b", r"\1s", s)
    return re.sub(r"\s+", " ", s).strip(" ,")


def _one_typo_away(word: str, words: Collection[str]) -> Optional[str]:
    """The word somebody meant to write: two letters swapped, one missing, one too many or one for another, in that
    order. The first letter is seldom wrong, and holding to it avoids most accidents."""
    letters = "abcdefghijklmnopqrstuvwxyz"
    cuts = range(1, len(word) + 1)
    for tries in (
        (word[:i] + word[i + 1] + word[i] + word[i + 2:] for i in cuts if i + 1 < len(word)),
        (word[:i] + word[i - 1] + word[i:] for i in cuts),
        (word[:i] + c + word[i:] for i in cuts for c in letters),
        (word[:i] + word[i + 1:] for i in cuts if i < len(word)),
        (word[:i] + c + word[i + 1:] for i in cuts if i < len(word) for c in letters),
    ):
        if found := next((t for t in tries if t != word and t in words), None):
            return found
    return None


INNER_ARTICLE_RE = re.compile(r"(?<= )(?:an?|the|una?|el|la|los|las) ")  # "la muerte de un hijo", "death of a child"


def _any(words) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_NUMBER = {"un": 1, "una": 1, "one": 1, "a": 1, "an": 1, "dos": 2, "two": 2, "tres": 3, "three": 3, "cuatro": 4, "four": 4, "cinco": 5, "five": 5, "seis": 6, "six": 6,
           "siete": 7, "seven": 7, "ocho": 8, "eight": 8, "nueve": 9, "nine": 9, "diez": 10, "ten": 10, "quince": 15, "fifteen": 15, "veinte": 20, "twenty": 20, "treinta": 30, "thirty": 30}
_N = rf"(\d+(?:\.\d+)?|{_any(_NUMBER)})"
_DECADES = {"veinte": 1920, "treinta": 1930, "cuarenta": 1940, "cincuenta": 1950, "sesenta": 1960, "setenta": 1970, "ochenta": 1980, "noventa": 1990,
            "twenties": 1920, "thirties": 1930, "forties": 1940, "fifties": 1950, "sixties": 1960, "seventies": 1970, "eighties": 1980, "nineties": 1990,
            "sesentera": 1960, "setentera": 1970, "ochentera": 1980, "noventera": 1990}
_DECADE = rf"((?:19|20)?\d0s?|{_any([*_DECADES, *(w + 's' for w in _DECADES if w.endswith('era')), *(w[:-1] + e for w in _DECADES if w.endswith('era') for e in ('o', 'os'))])})"
_FILM = r"(?:peliculas?|pelis?|films?|movies?|flicks?|cintas?|largometrajes?|cine|cinema)"

# "A short Korean crime thriller": up to three words between how long it is and what it is.
_UP_TO_A_FILM = rf"(?=(?:[a-z0-9]+ ){{0,3}}(?:{_FILM}|epics?|{_any(g for g in GENRES if ' ' not in g)})\b)"
_GENRE_RE, _COUNTRY_RE, _THEME_RE, _FACT_RE = (re.compile(rf"\b(?:{_any(t)})\b") for t in (GENRES, COUNTRIES, THEMES, FACT_WORDS))
# Words that say what kind of film, as opposed to what happens in it.
_KIND_WORDS = (frozenset(w for t in (GENRES, COUNTRIES, FACT_WORDS, STUDIOS, LANGUAGES, _DECADES) for form in t for w in form.split()) | frozenset(
    "peliculas pelicula pelis peli films film movies movie cine cinema algo something anything clasicas clasica recientes moderna modernas buena buenas pero but aunque muy y o and ,".split())) - ANYONE
_AGE_RE = re.compile(r"(?: (?:antigu|clasic|modern|viej|nuev)[oa]s?| recientes?)+$")  # "cine español antiguo corto" is still about the film
_ARTICLES = frozenset("un una unos unas el la los las a an the".split())
_OF_THE_PLOT = frozenset("musica danza pelo cabello".split())  # classical music, short hair: never the film
_TRANSLATED = frozenset(w for form in TAGS_ES for w in form.split())  # "éticos" is no typo of "épicos"
_GENERAL = frozenset(w for t in (GENRES, COUNTRIES) for form in t for w in form.split()) | FILLER  # "crime drama" is two genres, not a tag
# What a misspelt word is compared with: the words the rules can read.
_VOCABULARY = frozenset({w for t in (GENRES, COUNTRIES, THEMES, FACT_WORDS, PROVIDERS, STUDIOS, LANGUAGES, MOVEMENTS, FILLER, _NUMBER, _DECADES) for form in t for w in form.split() if len(w) >= 5}
                     | set("without directed written minutos minutes hours horas ganadora ganadoras premiada premiadas premiado premiados galardonada galardonadas ambientada parecida parecidas similar recientes clasica clasicas".split()))
_SPOKEN = ((r"\bpa\b", "para"), (r"\b(?:q|ke)\b", "que"), (r"\bthe u ,? ?s(?: ,(?= )|\b)(?: ?a\b)?|\b(?<=the )us\b", "usa"))

_WON = (r"(?:ganador[a-z]*|(?:multi ?)?premiad[oa]s?|galardonad[oa]s?|que (?:se )?(?:gan(?:o|a|an|e|en|aron)|han? ganado|hayan? ganado|tienen?)|con|winners?(?= (?:of|at|in))|winning|(?:that |which )?(?:have |has )?won)"
        r"(?: (?:de|del|en|of|un|una|algun|alguna|el|la|los|las|the|an?|at|in|premios?))*")
_NOMINATED = r"(?:nominad[oa]s?|candidat[oa]s?|nominated|nominees?)(?: (?:al?|en|los?|las?|for|to|the|an|premios?))*"
_BEST_AT, _FOR_BEST = (rf"(?:mejor|best) (?P<{group}>{_any(AWARD_FOR)}{other})" for group, other in (("before", ""), ("after", "|[a-z]+")))
_AWARD_RE = re.compile(
    rf"\b(?:(?:(?P<nominated>{_NOMINATED})|(?P<won>{_WON})) )?(?:(?:el|la|los|las|the) )?(?:(?P<top>{_BEST_AT}) (?:(?:en|del?|at|in) )?(?:(?:los?|las?|the) )?)?(?:premios? )?"
    rf"(?P<name>{_any(AWARDS)})\b(?:(?P<nominees> nominated| nominees?| nominations?)|(?P<winners> winners?| winning)|(?: (?:al?|for|de))?(?: (?:la|el|the))? {_FOR_BEST})*(?![a-z0-9])")
_AWARDED_RE = re.compile(r"\b(?:(?:multi ?)?premiad[oa]s?|galardonad[oa]s?|award winning|(?:prize|award) winners?|(?:con|que (?:tengan?|hayan? ganado)) (?:algun |muchos |varios )?premios?|ganador[a-z]* de (?:algun |muchos |varios )?premios?)\b")

_SHORT_FILM_RE = re.compile(r"\bcortometrajes?\b|\bshort films?\b|^(?:(?:un|unos|los|mejores) )*cortos?\b")
# "Corta" the adjective: "un asesino que corta cabezas" is a verb, and "más corta" measures against another film.
_SHORT_RE = re.compile(
    r"(?<!que )(?<!se )(?<!le )(?<!mas )\bcort(?:a|as|ita|itas)\b(?! (?:la|el|las|los|su|sus|un|una|con|a|al|en|cabezas|cuellos)\b)"
    + "|(?:" + "|".join(f"(?<=\\b{w} )" for w in ("algo", "muy", "thriller", "thrillers", "drama", "dramas", "documental", "documentales", "western", "westerns", "musical", "musicales"))
    + r")cort(?:o|os|ito|itos)\b"
    r"|\bcortit[oa]s?\b|\bno (?:(?:sea|sean|es|muy|demasiado|tan) )*larg(?:a|as|o|os)\b|\b(?:dure poco|no dure (?:mucho|demasiado))\b"
    r"|\bsomething short\b|\bshort (?=and |but )|\bshort (?!film|term|story|stories|lived)" + _UP_TO_A_FILM + r"|\bnot (?:too |very )?long\b(?! (?:ago|for|after))"
)
_LONG_RE = re.compile(rf"(?<!no sea )(?<!no sean )(?<!mas )\b(?:(?:muy|bien|bastante) )?larg(?:a|as)\b(?! (?:distancia|vida|noche|historia|espera))|\b(?:very |really )?long (?!distance|lost|time|term|night|shot|way){_UP_TO_A_FILM}")

# "como" and "like" are also plain words: they mean a film only where a film can follow (see `_split_like`).
_LIKE_RE = re.compile(
    r"\b(?:(?:muy )?(?:parecid|similar)[a-z]* (?:a|al)|del? (?:estilo|tipo|rollo) (?:a|de)|al estilo de|en la linea de|en plan|(?:un |del? )?rollo(?! \w+ico\b)|tipo|como|me (?:gusto|encanto|flipo)|(?:si te|que me) (?:gusto|encanto)|"
    r"similar to|in the (?:style|vein) of|along the lines of|(?:if you|i) (?:liked|loved|enjoyed)|reminiscent of|like) (.+)$")
_BUT_RE = re.compile(r"\s*,?\s*\b(?:pero|aunque|but|only|solo que|except)\b\s*,?\s*")
# (its name on screen, words, direction): `gravedad` is how heavy a film is, `humanidad` how warm (see mood_axes).
_COMPARE = (
    ("sadder", r"(?:mas |more )(?:trist(?:es?|on|ona|ones|onas)|dramatic[oa]|emotiv[oa]|emocionante|sad|emotional|moving|heartbreaking)|sadder", {"gravedad": 1, "humanidad": 1}),
    ("darker", r"(?:mas |more )(?:oscur[oa]s?|sombri[oa]s?|bestia|perturbador[a]?|cruda?|fri[oa]|dark|disturbing|bleak)|darker|bleaker|grimmer|colder", {"gravedad": 1, "humanidad": -1}),
    ("lighter", r"(?:mas |more )(?:liger[oa]s?|alegres?|light|lighthearted|cheerful)|(?:menos|less) (?:oscur[oa]s?|tristes?|dur[oa]s?|dens[oa]s?|serias?|dark|sad|heavy|bleak|serious)|lighter|happier", {"gravedad": -1}),
    ("warmer", r"(?:mas |more )(?:calid[oa]s?|human[oa]s?|tiern[oa]s?|optimistas?|esperanzador[a]?|heartwarming|hopeful|human|optimistic)|warmer", {"humanidad": 1}),
    (None, r"mas cort[oa]s?|mas breves?|shorter|(?:menos|less) larg[oa]s?|not as long", {"runtime": -1}), (None, r"mas larg[oa]s?|longer", {"runtime": 1}),
    (None, r"mas (?:nuev[oa]s?|recientes?|modern[oa]s?|actual(?:es)?)|newer|more (?:recent|modern)", {"year": 1}), (None, r"mas (?:antigu[oa]s?|viej[oa]s?|clasic[oa]s?)|older", {"year": -1}),
)
_MOODS = (
    ("moving", r"trist(?:es?|on|ona|ones|onas)|llorar(?: a moco tendido| a mares)?|llorera|lacrimogen[oa]s?|emotiv[oa]s?|conmovedor(?:a|as|es)?|desgarrador(?:a|as|es)?|sad|cry|crying|tearjerkers?|heartbreaking|moving|bittersweet|agridulces?|melancolic[oa]s?|melancholic|melancholy"),
    ("dark", r"oscur[oa]s?|sombri[oa]s?|perturbador(?:a|as|es)?|inquietantes?|turbi[oa]s?|sordid[oa]s?|angustios[oa]s?|asfixiantes?|opresiv[oa]s?|dark(?! (?:humou?r|comed))|disturbing|bleak|grim|unsettling|oppressive"),
    ("comforting", r"reconfortantes?|acogedor(?:a|as|es)?|feel ?good|feelgood|buen ?rollo|buenrollistas?|optimistas?|esperanzador(?:a|as|es)?|tiern[oa]s?|entranables?|cozy|cosy|comfort|comforting|heartwarming|wholesome|uplifting|hopeful|warm|calentit[oa]s?|que me animen?|animarme|alegrarme|cheer me up"),
    ("light", r"liger(?:it)?[oa]s?|alegres?|desenfadad[oa]s?|light|lighthearted|light hearted|para desconectar|desconectar|sin pensar|no thinking|easy watch|entretenid[oa]s?|entertaining|fun"),
    ("popcorn", r"palomiter[oa]s?|de palomitas|popcorn"),
)
MOOD_BOUNDS = {**QUADRANTS, "light": {"mood_gravedad_max": LO}}
# The same moods in the words the films are described with, for where the bounds leave nothing: no Pixar film is as grave
# as what the whole catalogue calls moving, but "Up" is the nearest of them.
MOOD_WORDS = {
    "moving": "tear-jerking, heartfelt, moving, poignant, emotional", "dark": "dark, disturbing, bleak, grim, oppressive",
    "comforting": "heartwarming, comforting, hopeful, tender, feel-good", "light": "light, funny, cheerful, easygoing, fun",
    "popcorn": "entertaining, spectacular, fast-paced, adventurous, fun",
}

_AUDIENCE_RE = re.compile(
    r"\b(?:para )?(?:ver )?(?:con|para) (?:mis? |los |las |unos |unas |el |la )?(?:ninos?|ninas?|hij[oa]s?|peques?|crios|sobrin[oa]s?|niet[oa]s?|toda la familia)(?: (?:pequenos?|de \w+ anos))?\b"
    r"|\b(?:en|para la|para ver en) familia\b|\b(?:para )?todos los publicos\b|\b(?:que (?:les )?gusten? a|para|for) (?:los |mis |the |my )?(?:padres e hijos|parents and (?:kids|children)|kids and parents)\b|\bque (?:les )?gusten? a (?:los |mis |las |toda la )(?:ninos|ninas|hij[oa]s|peques|crios|familia)\b|\bparents and (?:kids|children)\b|\bpadres e hijos juntos\b|\b(?:peli|pelicula|pelis|peliculas|cine) (?:familiar(?:es)?|infantil(?:es)?)\b|\binfantil(?:es)?\b"
    r"|\bfamily[ -]friendly\b|\bkid[ -]friendly\b|\bfor (?:the whole family|all ages|kids|children|my kids|the kids|families)\b|\bwith (?:my |the )?(?:kids|children|family)\b|\b(?:a )?family (?:movies?|films?|night)\b|\b(?:kids|childrens?) (?:movies?|films?)\b")
_OPEN_RE = re.compile(r"\b(?:no se que ver|que (?:puedo |podemos )?ver(?: hoy)?$|sorprendeme|sorprendenos|surprise me|what (?:should|can) (?:i|we) watch|what to watch|cualquier cosa|lo que sea|anything good|algo bueno|recommend me something|dime una peli|algo para ver(?: hoy)?)\b")
_QUALITY_RE = re.compile(
    r"\b(?:(?:las|los|lo|la|el|the|mis)? ?(?:mejor|mejores|best)(?! amig| friend)(?: valorad[oa]s?| puntuad[oa]s?| rated)?(?: of all time| de la historia| de todos los tiempos| ever(?: made)?)?|(?:muy )?bien valorad[oa]s?|(?:muy )?bien puntuad[oa]s?|aclamad[oa]s?(?: por la critica)?|obras? maestras?|imprescindibles?|peliculazos?|peliculon(?:es)?|muy buen[oa]s?"
    r"|(?:critically |highly )?acclaimed|well rated|highly rated|top rated|masterpieces?|must see|must watch|really good|great|essential|top)\b")
_GEM_RE = re.compile(r"\b(?:de culto|cult (?:classics?|films?|movies?)|hidden gems?|joyas? (?:ocultas?|escondidas?|desconocidas?)|joyitas?|underrated|subestimad[oa]s?|infravalorad[oa]s?|(?:poco|menos) conocid[oa]s?|desconocid[oa]s?|obscure|lesser known|little known|underseen|que (?:no conozca|casi )?nadie (?:conozca|conoce|ha visto)|nobody has seen)\b")
_BLOCKBUSTER_RE = re.compile(r"\b(?:blockbusters?|taquillazos?|taquiller[oa]s?|superproduccion(?:es)?|(?:muy )?(?:famosas?|famosos?|conocidas?|conocidos?|populares|popular|mainstream)|well known)\b")
_CREW_CUES = (
    ("composer", r"(?:la )?(?:musica|banda sonora|bandas sonoras|bso|score|music|soundtrack|composed|scored)"),
    ("cinematographer", r"(?:la )?(?:direccion de fotografia|director de fotografia|fotografia|cinematography|shot)"),
    ("writer", r"(?:el )?(?:guion|guiones|guionista|escrit[oa]s?|written|screenplay|script)"),
)
_OCCASION_RE = re.compile(
    r"\b(?:(?:para|to|for|que|i can) )*(?:(?:ver(?:l[ao]s?)?|watch(?: it)?|watching|see) )?(?:con|with) (?:mis?|my) (?:madre|padres?|mama|papa|novi[oa]|pareja|chic[oa]|marido|mujer|amig[oa]s?|colegas|abuel[oa]s?|suegr[oa]s?|herman[oa]s?|"
    r"mother|father|mum|mom|dad|parents|girlfriend|boyfriend|partner|wife|husband|friends|mates|grandma|grandmother|grandparents|brother|sister)\b"
    r"|\b(?:(?:para|for|to watch|ver|en|on|un|una|el|los|a|this|este|esta|my|mi) )+(?:(?:rainy|lazy|cold|cozy|quiet|lluvios[oa]) )?(?:lunes|martes|miercoles|jueves|viernes|sabados?|domingos?|mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?|finde|fin de semana|weekend)"
    r"(?: (?:por|en|de|a) la)?(?: (?:tarde|noche|manana|afternoon|evening|night|morning))?(?: (?:lluvios[oa]|de lluvia|tont[oa]|de resaca))?\b"
    r"|\b(?:para|for) (?:(?:una?|a|la|the|esta|this) )?(?:(?:rainy|cold|lazy|quiet) )?(?:tardes?|noches?|night|evening|afternoon|day|dia|cita|date night|date)(?: (?:de (?:lluvia|invierno|verano|pelis|sofa(?: y manta)?|chicas|amigos)|lluvios[oa]|in))?\b"
    r"|\b(?:movie night|date night|noche de pelis|(?:(?:para )?ver )?en un rato|(?:para )?ver(?:l[ao])? sol[oa]s?|watch alone|de madrugada|late at night|after work|antes de dormir|before bed|a solas|in bed|en la cama|en el sofa)\b")
_NOT_FOR_KIDS_RE = re.compile(
    r"\b(?:(?:que )?no (?:(?:sea|sean|es|son) )?|not |nada )(?:(?:para|for) (?:(?:los |unos |the |mis |my )?(?:ninos|crios|peques|kids|children)|(?:toda |the |la )*(?:whole )?(?:familia|family))|infantil(?:es)?|familiar(?:es)?|childish)\b")
_SAD_RE = re.compile(rf"\b(?:{_MOODS[0][1]}|{_MOODS[1][1]}|deprimentes?|depressing)\b")
_LINK = r"(?:y|e|ni|o|u|or|and|nor)"
_NOT_RE = re.compile(
    r"\b(?:(?P<without>sin|without|no)|que no (?:sean?|es|son|tengan?|haya|salgan?|incluyan?|vayan? de)|(?:that|which) (?:are|is) not|that (?:aren|isn) t|(?:pero|but) (?:no|not)(?: (?:de|sean?))?|nada de|excepto|menos|except|no (?:sean?|quiero)|not|non)"
    r" (?:(?:demasiad[oa]s?|tant[oa]s?|tan|mucho|mucha|muy|ningun[a]?|de|del|un[oa]?|la|las|los|el|a|an|any|the|too|too much|too many|so much|so many|that much|in|from|set in|rollos?|cosas?|escenas?|momentos?|scenes?|moments?) )*")
_ABOUT_RE = re.compile(r"\b(?:sobre|acerca de|about|(?:la |the )?(?:vida|life|biografia|biopic|historia|story) (?:de|del|of)|que (?:va|van|vaya|vayan|trata|tratan|trate|traten|habla|hablan|hable|hablen) (?:de|sobre))\b")


def _amount(word: str) -> float:
    return _NUMBER.get(word) or float(word)


def _decade(word: str) -> int:
    base = re.sub(r"o?s$", "", word) if word not in _DECADES else word
    for candidate in (word, word.rstrip("s"), base + "a", base):
        if candidate in _DECADES:
            return _DECADES[candidate]
    digits = word.rstrip("s")
    return int(digits) if len(digits) == 4 else (2000 if int(digits) <= 10 else 1900) + int(digits)


class _Reader:
    def __init__(self, text: str, known: Known, capitals: frozenset, against: bool):
        self.text = self.subject = text
        self.against = against  # a film to compare with
        self.known, self.capitals = known, capitals
        self.fields: dict = {}
        self.tags: List[str] = []
        self.compare: Dict[str, int] = {}
        self.labels: Dict[str, str] = {}
        self.rest: List[str] = []

    def take(self, pattern, *, theme: bool = False):
        """Next match, blanked out so nothing reads it again. A theme stays in the text that is searched by meaning."""
        m = re.search(pattern, self.text) if isinstance(pattern, str) else pattern.search(self.text)
        if m:
            self.blank(m.start(), m.end(), theme=theme)
        return m

    def blank(self, start: int, end: int, *, theme: bool = False) -> None:
        hole = "~" * (end - start)
        self.text = self.text[:start] + hole + self.text[end:]
        if not theme:
            self.subject = self.subject[:start] + hole + self.subject[end:]

    def add(self, name: str, values) -> None:
        have = self.fields.setdefault(name, [])
        have += [v for v in values if v not in have]

    def add_tag(self, tag: str, said: str) -> None:
        self.labels.setdefault(tag, said)
        if tag not in self.tags:
            self.tags.append(tag)
        # "Terror psicológico" is a theme and still has to be horror.
        if genres := ["Comedy", "Romance"] if tag == "romcom" else [
                g for g in ("Horror", "Thriller", "Comedy", "Drama", "Animation", "Western", "Mystery") if g.lower() in (tag.split() if g in ("Horror", "Thriller", "Comedy") else tag.split()[-1:])]:
            self.add("include_genres", genres)

    # ── one method per thing a request can say ─────────────────────────────
    def asides(self) -> None:
        self.take(r"\b(?:que no (?:haya|hayamos|he|hemos) visto(?: (?:ya|todavia|aun))?|(?:that )?(?:i|we) (?:haven t|have not|havent) (?:seen|watched)(?: yet)?|sin ver)\b")

    def comparisons(self) -> None:
        if not self.against:
            return
        for name, pattern, change in _COMPARE:
            if self.take(rf"\b(?:(?:un poco|algo|a bit|much|mucho) )?(?:{pattern})\b"):
                self.compare.update(change)
                if name:
                    self.fields["mood"] = name

    def _of_the_film(self, start: int) -> bool:
        """Whether what goes before `start` speaks of the film ("un thriller…") and not of its plot ("un hombre…")."""
        before = _AGE_RE.sub("", self.text[:start].rstrip()).split()
        return not before or before[-1] in _KIND_WORDS or before[-1].endswith("~")

    def _after_a_theme(self, start: int) -> bool:
        """"Cine quinqui corto" is a short film; "un viaje corto" is a short trip."""
        before = _AGE_RE.sub("", self.text[:start].rstrip()).split()
        return len(before) > 1 and before[-2] not in _ARTICLES and before[-1] not in _OF_THE_PLOT and bool(before[-1] in THEMES or self._tag(before[-1]))

    def _of_a_thing(self, start: int, end: int) -> bool:
        """"Una casa antigua", "una antigua leyenda", "música clásica": something in the film, and not the film."""
        before, after = self.text[:start].split(), self.text[end:].split()
        if not before or before[-1] in _OF_THE_PLOT:
            return bool(before)
        if before[-1] in _ARTICLES:
            return bool(after) and after[0] not in _KIND_WORDS | FILLER and not re.search(rf"\b(?:{_FILM})\b", " ".join(after[:3]))
        return len(before) > 1 and before[-2] in _ARTICLES and not self._of_the_film(start)

    def exclusions(self) -> None:
        if self.take(_NOT_FOR_KIDS_RE):
            self.add("exclude_genres", ["Family"])
        for m in list(_NOT_RE.finditer(self.text)):
            before = self.text[:m.start()].split()
            if m["without"] and before and before[-1] in ANYONE:
                continue  # "un hombre sin pasado"
            asked = not m["without"] or self._of_the_film(m.start())
            end, found = m.end(), False
            while True:
                link = re.match(rf"\s*(?:,|{_LINK})\s+(?:(?:de|sin|without|que sean?|sean?|tengan?|haya|con|tant[oa]s?|too much|rollos?|cosas?|escenas?|momentos?|scenes?|moments?) )*", self.text[end:]) if found else None
                if found and not link:
                    break
                start = end + (link.end() if link else 0)
                hit = next((x for x in ((kind, rx.match(self.text, start)) for kind, rx in (
                    ("fact", _FACT_RE), ("theme", _THEME_RE), ("genre", _GENRE_RE), ("country", _COUNTRY_RE), ("mood", _SAD_RE))) if x[1]), None)
                if hit:
                    self._exclude(hit[0], hit[1].group(0))
                    end, found = hit[1].end(), True
                    continue
                if (scares := re.match(r"(?:sustos?|jump ?scares?|scares?)\b(?= *(?:$|,|y |o |ni |and |or ))", self.text[start:])) and not re.search(r"\b(?:terror|horror|miedo)\b", self.text):
                    self.add("exclude_genres", ["Horror"])  # said of a horror film it is another thing, and no row tells
                    end, found = start + scares.end(), True
                    continue
                # "Sin sustos baratos": nothing in the catalogue tells, so it is said instead of ignored.
                word = re.match(rf"[a-z]+(?: (?!{_LINK}\b)[a-z]+)?(?= *(?:$|,|{_LINK}\b))|[a-z]+", self.text[start:])
                # "Sin bichos ni aliens": what follows is a thing of films, so this is a list of what is not wanted.
                asked = asked or bool(word and (then := re.match(rf" {_LINK} ", self.text[start + word.end():])) and _THEME_RE.match(self.text, start + word.end() + then.end()))
                # "Sin payasos": no table has them, the catalogue does.
                if word and asked and (tagged := next((w for w in (word.group(0), word.group(0).split()[0]) if w not in FILLER and self._tag(w)), None)):
                    self._exclude("tag", tagged)
                    end, found = start + len(tagged), True
                    continue
                if word and word.group(0).split()[0] not in FILLER and asked and (found or not m.group(0).startswith(("not ", "menos ")) and not re.match(r"no (?!\w+$)", m.group(0))):
                    self.add("not_applied", [f"{'no' if m['without'] is None else m['without']} {word.group(0)}"])
                    end, found = start + word.end(), True
                    continue
                break
            if found:
                self.blank(m.start(), end)

    def _exclude(self, kind: str, word: str) -> None:
        if kind == "mood":
            self.fields.update(mood="light", mood_bounds=dict(MOOD_BOUNDS["light"]))
        elif kind == "country":
            self.add("exclude_countries", COUNTRIES[word])
        elif kind == "genre":
            self.add("exclude_genres", [GENRES[word]])
        else:
            tag = FACT_WORDS[word] if kind == "fact" else THEMES[word] if kind == "theme" else self._tag(word)
            terms = ALSO_EXCLUDES.get(tag, [tag])
            self.add("exclude_terms", terms)
            self.labels[terms[0]] = word

    def settings(self) -> None:
        """Where and when it happens. "Ambientada en Japón" is not "japonesa", nor "in the 80s" the year it was made."""
        cue = r"(?:ambientad[oa]s?|situad[oa]s?|que (?:pasan?|pase|pasen|transcurren?|transcurra|ocurren?|ocurra|sucede)|rodad[oa]s?|set|that takes? place|taking place)(?: (?:en|in|on|at|during|durante|a))?"
        for table, weak in ((SETTING_PERIODS, r"(?:de|en|sobre|about|in|during|durante|of)"), (PLACES, r"(?:en|in|on|at|por)")):
            while m := self.take(rf"\b(?:{cue}|{weak}) ({_any(table)})\b"):
                self.add("facts", [table[m.group(1)]])
                self.labels[table[m.group(1)]] = m.group(1)
        for form in SETTING_PERIODS:
            if self.take(rf"\b{re.escape(form)}\b"):
                self.add("facts", [SETTING_PERIODS[form]])
                self.labels[SETTING_PERIODS[form]] = form
        if m := self.take(rf"\b{cue} (?:los |the |los anos |anos )?(?:anos )?{_DECADE}\b"):
            self.add("facts", [f"{_decade(m.group(1))}s"])
        for m in list(re.finditer(rf"\b(?:{cue}|sobre|about|en|in) (?:la |the )?({_any(COUNTRIES)})\b", self.text)):
            place = COUNTRIES[m.group(1)][0].lower()
            if len(COUNTRIES[m.group(1)]) <= 3 and (place in self.known.tags or not self.known.tags):
                self.add("facts", [place])
                self.labels[place] = m.group(1)
                self.blank(m.start(), m.end())

    def movements(self) -> None:
        while m := self.take(rf"\b(?:{_any(MOVEMENTS)})\b", theme=True):
            countries, first, last, tag, genre = MOVEMENTS[m.group(0)]
            if countries:
                self.add("countries", countries)
            if first:
                self.fields.update(year_min=first, year_max=last)
            if genre:
                self.add("include_genres", [genre])
            if tag:
                self.add_tag(tag, m.group(0))

    def platforms(self) -> None:
        while m := self.take(rf"\b(?:(?:que (?:esten?|haya|hay)|disponibles?|available|streaming|ver) )?(?P<cue>en|on|in|de|from) (?P<name>{_any(PROVIDERS)})\b"):
            if m["cue"] in ("de", "from") and m["name"] in PROVIDERS_AFTER_A_CUE:
                break
            self.add("providers", PROVIDERS[m["name"]])
        while m := self.take(rf"\b(?:{_any(set(PROVIDERS) - PROVIDERS_AFTER_A_CUE)})\b"):
            self.add("providers", PROVIDERS[m.group(0)])
        while m := self.take(rf"\b(?:(?:que (?:esten?|haya|hay)|disponibles?|available|streaming) )?(?:en|on|in) ({_any(UNKNOWN_PLATFORMS)})\b"):
            self.add("not_applied", [UNKNOWN_PLATFORMS[m.group(1)]])
        # "Disney" alone is the studio; "en Disney" is where it is seen.
        if self.take(r"\b(?:en|on) disney\b"):
            self.add("providers", PROVIDERS["disney plus"])

    def awards(self) -> None:
        for m in list(_AWARD_RE.finditer(self.text)):
            name, best = AWARDS[m["name"]], m["before"] or m["after"]
            nominated = m["nominated"] or m["nominees"]
            weak = not m["won"] or m["won"].startswith(("con", "que tiene")) and name not in ("goya", "cesar")  # "con un festival"
            if m["name"] in AWARDS_AFTER_A_CUE and weak and not (nominated or best or m["winners"]):
                continue
            if (person := re.match(r"[a-z]+ [a-z]+", self.text[m.start("name"):])) and person.group(0) in self.known.people:
                continue  # Oscar Isaac
            self.blank(m.start(), m.end())
            category = AWARD_FOR.get(best)
            award = TOP_PRIZE[name] if category == "best film" and name in TOP_PRIZE else f"{name} {category}" if category else name
            if nominated and name == "oscar":
                self.add("facts", ["oscar nominated"])
            elif nominated:
                self.add("not_applied", [m.group(0)])
            else:
                known = award in AWARD_FILMS and bool(category or not best)
                if not known and best:  # "Goya a mejor vestuario": who won a Goya is known, what for is not
                    self.add("not_applied", [f"{'best' if 'best' in m.group(0) else 'mejor'} {best}"])
                if name == "oscar" and not (known and category):
                    self.fields["min_oscar_wins"] = 1
                    continue
                self.add("awards", [award if known else name])
                start, end = m.start("top" if m["top"] and known else "name"), m.end("after" if m["after"] and known else "name")
                self.labels[award if known else name] = m.group(0)[start - m.start():end - m.start()]
        while m := self.take(rf"\b(?:(?:{_NOMINATED}|{_WON}) )?(?:(?:el|la|los|las|the) )?({_any(UNKNOWN_AWARDS)})(?: (?:winners?|winning))?\b"):
            self.add("not_applied", [UNKNOWN_AWARDS[m.group(1)]])
        if (m := _AWARDED_RE.search(self.text)) and self._of_the_film(m.start()) and not (
            re.search(r"\b(?:una?|el|la|an?|the) $", self.text[:m.start()]) and (then := re.match(r" ([a-z]+)", self.text[m.end():])) and then.group(1) not in _KIND_WORDS  # "una premiada actriz"
        ):
            self.blank(m.start(), m.end())
            self.add("awards", ["any award"])
            self.labels["any award"] = m.group(0)

    def _adjective(self, word: str, after_a_theme: bool = False) -> bool:
        """"Un documental largo": said of the film. "Un viaje largo" is not."""
        for m in re.finditer(rf"\b{word}\b", self.text):
            if self._of_the_film(m.start()) or (after_a_theme and self._after_a_theme(m.start())):
                self.blank(m.start(), m.end())
                return True
        return False

    def occasions(self) -> None:
        """When and with whom it will be seen says nothing of the film: "para un domingo por la tarde" found *Sunday*s."""
        for _ in range(2):
            if (m := self.take(_OCCASION_RE)) and re.search(r"rainy|lluvi|lazy|cozy|sofa", m.group(0)):
                self.fields.update(mood="comforting", mood_bounds=dict(MOOD_BOUNDS["comforting"]))  # that much it does say

    def runtime(self) -> None:
        if self.take(_SHORT_FILM_RE):
            self.fields["max_runtime_minutes"] = SHORT_FILM_MINUTES
            return
        short = self.take(_SHORT_RE) or self._adjective("(?<=. )cortos?", after_a_theme=True)
        long = self.take(_LONG_RE) or self._adjective("largos?", after_a_theme=True)
        hours = r"(?:h|horas?|hours?|hrs?)"
        half = r"(?: (?:y media|and a half|and half))?"
        span = rf"(?:{_N} ?{hours}(?P<half>{half})(?: y? ?(?P<extra>\d+) ?(?:min|minutos|minutes))?|{_N} ?(?:min|mins|minutos?|minutes?)|(?P<hh>hora y media|an hour and a half)|media hora|half an hour)"
        less = r"(?:(?:que )?(?:dure[n]?|duren|de|con)? ?(?:menos de|como mucho|maximo(?: de)?|no mas de|hasta|que no pasen? de|no pasen? de|under|less than|at most|no longer than|shorter than|max|within))"
        more = r"(?:(?:que )?(?:dure[n]?|de|con)? ?(?:mas de|al menos|minimo(?: de)?|por encima de|over|more than|at least|longer than|of more than|running over))"
        if m := self.take(rf"\b(?:(?P<less>{less})|(?P<more>{more})|(?P<about>de|que dure[n]?|dure[n]?|of|unas?|around|about)) {span}(?: o menos| or less| long| maximo| como mucho| at most| tops| de duracion)?\b") or self.take(rf"\b{span}(?P<less> maximo| o menos| or less| max| como mucho| at most| tops)\b"):
            g = m.groupdict()
            numbers = [x for x in m.groups() if x and re.fullmatch(_N, x) and x != g.get("extra")]
            if g["hh"]:
                minutes = 90
            elif not numbers:
                minutes = 30
            else:
                in_hours = re.search(rf"{re.escape(numbers[0])} ?{hours}\b", m.group(0))
                minutes = int(_amount(numbers[0]) * (60 if in_hours else 1)) + (30 if g["half"] else 0) + int(g["extra"] or 0)
            if g.get("more"):
                self.fields["min_runtime_minutes"] = minutes
            else:
                self.fields["max_runtime_minutes"] = minutes
        elif long:
            self.fields["min_runtime_minutes"] = LONG_MIN_MINUTES
        if short:
            self.fields.setdefault("max_runtime_minutes", SHORT_MAX_MINUTES)
            if self.fields["max_runtime_minutes"] > SHORT_FILM_MINUTES:
                self.fields.setdefault("min_runtime_minutes", SHORT_FILM_MINUTES)

    def ratings(self) -> None:
        if m := self.take(r"\b(?:con |with )?(?:una? )?(?:(?:nota|puntuacion|rating|rated|score)s? )?(?:de |of )?(?:mas de(?: un)?|superior(?:es)? a|por encima de|over|above|at least(?: a)?|al menos(?: un)?|minimo(?: de)?|)\s*(\d(?:\.\d)?)\+?(?: o mas| or more| or higher)?(?: (?:en|on|in|de)) imdb\b|\bimdb (?:de )?(?:mas de |over |above |superior a |al menos )?(\d(?:\.\d)?)\+?"):
            self.fields["min_imdb_rating"] = float(m.group(1) or m.group(2))

    def years(self) -> None:
        now, y = date.today().year, r"((?:19|20)\d\d)"
        first = last = None
        if m := self.take(rf"\b(?:entre|between|from|de|desde) (?:el |los |los anos |the )?{y} (?:y|a|hasta|al|and|to) (?:el |los |the )?{y}\b"):
            first, last = sorted((int(m.group(1)), int(m.group(2))))
        elif m := self.take(rf"\b(?:entre|between|from|de|desde) (?:los (?:anos )?|the )?{_DECADE} (?:y|a|hasta|and|to) (?:los (?:anos )?|the )?{_DECADE}\b"):
            first, last = _decade(m.group(1)), _decade(m.group(2)) + 9
        elif m := self.take(rf"\b(?:(?P<early>principios de|comienzos de|early)|(?P<late>finales de|fines de|late)|mediados de|mid)(?: (?:los|the))?(?: anos)? {_DECADE}\b"):
            start = _decade(m.group(3))
            first, last = (start, start + 3) if m["early"] else (start + 6, start + 9) if m["late"] else (start + 3, start + 7)
        elif m := self.take(rf"\b(?:antes de|anterior(?:es)? a|previas? a|hasta|before|prior to|pre|up to)(?: (?:los|el|the))?(?: anos)? (?:{y}|{_DECADE})\b"):
            last = int(m.group(1)) - 1 if m.group(1) else _decade(m.group(2)) - 1
        elif m := self.take(rf"\b(?:despues de|posterior(?:es)? a|a partir de(?:l)?|desde|since|after|post)(?: (?:los|el|the))?(?: anos)? (?:{y}|{_DECADE})\b"):
            first = int(m.group(1)) if m.group(1) else _decade(m.group(2))
        elif m := self.take(rf"\b(?:de |en |from |in )?(?:los |las |the )?(?:ultim[oa]s?|last|past)(?: {_N})? (?P<unit>anos?|years?|decadas?|decades?)\b"):
            first = now - int(_amount(m.group(1) or "un") * (10 if m["unit"].startswith("dec") else 1))
        elif self.take(r"\b(?:de |del |from )?(?:este ano|this year)\b"):
            first = last = now
        elif self.take(r"\b(?:del? )?(?:ano pasado|last year)\b"):
            first = last = now - 1
        elif self.take(r"\b(?:del? )?(?:siglo (?:xxi|21)|21st century)\b"):
            first = 2001
        elif self.take(r"\b(?:del? )?(?:siglo (?:pasado|xx|20)|20th century)\b"):
            last = 2000
        else:
            decades = []
            while m := self.take(rf"\b(?:(?:de|en|from|in|y|and|o|or) )?(?:los |las |the )?(?:(?:anos|decada de los|decada de|decadas de los) )?{_DECADE}\b"):
                decades.append(_decade(m.group(1)))
            singles = []
            while m := self.take(rf"\b(?:(?:de|del|en|from|in|of) )?(?:el )?(?:ano )?{y}\b"):
                singles.append(int(m.group(1)))
            spans = [(d, d + 9) for d in decades] + [(s, s) for s in singles]
            if spans:
                first, last = min(a for a, _ in spans), max(b for _, b in spans)
        # The words of an age, unless they already come with a date: "clásicos de los 90" are from the nineties.
        dated = first is not None or last is not None
        if self.take(r"\b(?:(?:mas |most )?recientes?|nuevas|nuevos|novedades|estrenos?(?: recientes)?|actuales|recent|new|latest)\b") and not dated:
            first = now - RECENT_YEARS
        elif self.take(r"\b(?:modern[oa]s?|modern|contemporane[oa]s?|contemporary)\b") and not dated:
            first = MODERN_YEAR_MIN
        elif (m := re.search(r"\b(?:clasic[oa]s?|clasicazos?|classics?|antigu[oa]s?|vintage|golden age|epoca dorada)\b", self.text)) and not self._of_a_thing(*m.span()):
            self.blank(*m.span())
            last = last if dated else CLASSIC_YEAR_MAX
        elif self._adjective(r"(?:viej[oa]s?|old|older)(?! (?:man|men|woman|women|people|lady|ladies|friends?|couple|house|boy|amig|hombre|mujer))") and not dated:
            last = CLASSIC_YEAR_MAX
        if first is not None or last is not None:
            self.fields.update(year_min=first, year_max=last)

    def people(self) -> None:
        about = _ABOUT_RE.search(self.text)
        tokens = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[a-z0-9]+", self.text)]
        for size in (4, 3, 2):
            for i in range(len(tokens) - size + 1):
                name = " ".join(t[0] for t in tokens[i:i + size])
                if name in self.known.people and self.text[tokens[i][1]:tokens[i + size - 1][2]] == name:
                    if about and about.end() <= tokens[i][1] and "," not in self.text[about.end():tokens[i][1]]:
                        return  # "sobre Truman Capote": he is the subject, not in the credits
                    return self._credit(name, tokens[i][1], tokens[i + size - 1][2])

    def credited_surname(self) -> None:
        """"Música de Hisaishi", before "música" is read as a genre."""
        self.surname(credited=True)

    def surname(self, credited: bool = False) -> None:
        if "crew_name" in self.fields:
            return
        cue = r"(?:de|by|con|with|starring|from|por)"
        whole = re.sub(r"[~ ,]+", " ", self.text).strip()
        for m in re.finditer(r"[a-z]+", self.text):
            role = self._cue(m.start())[0]
            if credited and not role:
                continue
            cued = role or re.search(rf"\b{cue} $", self.text[:m.start()])
            for size in (3, 2, 1):
                hit = re.match(rf"[a-z]+(?: [a-z]+){{{size - 1}}}\b", self.text[m.start():])
                if not hit:
                    continue
                name, last = hit.group(0), hit.group(0).split()[-1]
                jobs = [role] if role else ["composer", "writer", "cinematographer"]
                person = next((self.known.surnames[k] for k in (*([f"{role}:{name}"] if role else []), name, *(f"{j}:{name}" for j in jobs)) if k in self.known.surnames), None)
                if last in FILLER or (last in self.known.common_words and last not in self.capitals):
                    continue
                if person is None and size == 1 and len(name) >= 6 and name not in self.known.tags:
                    person = self.known.surnames.get(_one_typo_away(name, self.known.surnames) or "")
                if person and (cued or not re.search(r"\b(?:en|in) $", self.text[:m.start()]) and all(x in FILLER for x in whole.replace(name, " ").split())):
                    return self._credit(person, m.start(), m.start() + len(name))

    def _cue(self, start: int) -> Tuple[Optional[str], int]:
        """The job the words before a name give them, and where those words begin."""
        before = self.text[:start].rstrip()
        for role, cue in _CREW_CUES:
            if m := re.search(rf"\b(?:con )?{cue}(?: (?:es|is))?(?: (?:de|del|by|of|por))?$", before):
                return role, m.start()
        if m := re.search(r"\b(?:(?:starring|featuring|protagonizad[oa]s? por|interpretad[oa]s? por|en las? que (?:salga|sale|aparece|aparezca)|donde (?:sale|salga)|where)|(?:actor|actriz|actress))$", before):
            return "actor", m.start()
        if m := re.search(r"\b(?:dirigid[oa]s? por|directed by|(?:del|de la) directora?|director|directora)$", before):
            return "director", m.start()
        return None, start

    def _credit(self, name: str, start: int, end: int) -> None:
        display, roles = self.known.people[name]
        role, cue_start = self._cue(start)
        if role is None and (m := re.search(r"\b(?:con|with)$", self.text[:start].rstrip())):
            role, cue_start = "actor", m.start()
        if role is None or not roles.get(role):
            directed, acted = roles.get("director", 0), roles.get("actor", 0)
            role = "director" if directed and (directed >= 3 or not acted) and directed * 3 >= acted else "actor" if acted else max(roles, key=lambda r: roles[r])
        # In English the job can follow: "Ennio Morricone music", "Aaron Sorkin screenplay".
        for job, cue in _CREW_CUES:
            if roles.get(job) and (m := re.match(rf" (?:{cue})\b", self.text[end:])):
                role, end = job, end + m.end()
        self.fields.update(crew_role=role, crew_name=display)
        self.blank(cue_start, end)

    def facts(self) -> None:
        while m := self.take(_FACT_RE):
            self.add("facts", [FACT_WORDS[m.group(0)]])

    def audience_and_wishes(self) -> None:
        if (m := _AUDIENCE_RE.search(self.text)) and (not m.group(0).startswith("infantil") or self._of_the_film(m.start())):  # "abuso infantil" is no film for children
            self.blank(m.start(), m.end())
            self.fields["audience_request"] = True
            self.add("include_genres", ["Family"])
            self.fields["mpaa_ratings"] = ["G", "PG"]
        if self.take(_GEM_RE):
            self.fields["popularity_vibe"] = "hidden_gem"
        elif self.take(_BLOCKBUSTER_RE):
            self.fields["popularity_vibe"] = "blockbuster"
        if self.take(_OPEN_RE):
            self.fields["open_request"] = True
        if self.take(_QUALITY_RE):
            self.fields["min_vectorbox_score"] = GOOD_MIN_VBS

    def mood(self) -> None:
        for name, words in _MOODS:
            if self.take(rf"\b(?:(?:muy|algo|un poco|bastante|(?:que )?(?:(?:me|te|nos) )?(?:hagan?|hacen?)|hazme|makes? (?:me|you|us)|very|really|a good) )*(?:{words})\b", theme=True) and "mood" not in self.fields:
                self.fields.update(mood=name, mood_bounds=dict(MOOD_BOUNDS[name]))

    def studios(self) -> None:
        for m in list(re.finditer(rf"\b(?:(?P<cue>de|by|from|studio|estudios?) )?(?P<name>{_any(STUDIOS)})\b", self.text)):
            if m["name"] in STUDIOS_AFTER_A_CUE and (not m["cue"] or m["name"] == "neon" and m["cue"] == "de"):  # "luces de neón"
                continue
            self.add("production_companies", STUDIOS[m["name"]])
            self.blank(m.start(), m.end())
        # Any other the catalogue knows, when it is said to be one: "del estudio Kyoto Animation".
        for m in list(re.finditer(r"\b(?:(?P<sure>(?:del? )?(?:la )?(?:estudios?|studios?|productora)|produced by|producid[oa]s? por)|de|by|from) (?=([a-z0-9]+(?: [a-z0-9]+){0,3}))", self.text)):
            words = m.group(2).split()
            for size in range(len(words), 0 if m["sure"] else 1, -1):
                if name := self.known.companies.get(" ".join(words[:size])):
                    self.add("production_companies", [name])
                    self.blank(m.start(), m.end() + len(" ".join(words[:size])))
                    break

    def languages(self) -> None:
        if m := self.take(rf"\b(?:en|in|hablad[oa]s? en|spoken in) ({_any(LANGUAGES)})(?: language)?\b") or self.take(rf"\b(?:{_any(w for w, iso in LANGUAGES.items() if iso in LANGUAGES_THAT_ARE_A_CINEMA)})\b"):
            self.fields["original_language"] = LANGUAGES[m.group(1) if m.re.groups and m.group(m.re.groups) else m.group(0)]

    def themes(self) -> None:
        self.catalogue_tags(before_ours=True)
        while m := self.take(_THEME_RE, theme=True):
            self.add_tag(THEMES[m.group(0)], m.group(0))

    def _tag(self, said: str) -> Optional[str]:
        forms = (said, said[:-1] if said.endswith("s") else said, re.sub("ies$", "y", said), re.sub("es$", "", said))
        return next((self.known.tags[f] for f in forms if f in self.known.tags), None)

    def catalogue_tags(self, before_ours: bool = False) -> None:
        """`before_ours`: the names of several words that take in a theme of ours whole ("muñeco de nieve" is a snowman, not
        a doll) and leave the countries alone ("mafia italiana" is the mafia, and Italian)."""
        ours = [m.span() for m in _THEME_RE.finditer(self.text)] if before_ours else []
        words = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[a-z0-9]+", self.text)]
        for size in (5, 4, 3, 2) if before_ours else (5, 4, 3, 2, 1):
            for i in range(len(words) - size + 1):
                start, end = words[i][1], words[i + size - 1][2]
                said = INNER_ARTICLE_RE.sub("", self.text[start:end])
                if "~" in said or "," in said or ((said in FILLER or said in GENRES or said in COUNTRIES or len(said) < 4) if size == 1 else all(w in _GENERAL for w in said.split())) or (
                    before_ours and any(w in COUNTRIES for w in said.split())) or any(a < end and start < b and not (start <= a and b <= end and end - start > b - a) for a, b in ours):
                    continue
                if tag := self._tag(said):
                    self.add_tag(tag, self.text[start:end])
                    self.blank(start, end, theme=True)

    def genres(self) -> None:
        about = _ABOUT_RE.search(self.text)
        for m in list(_GENRE_RE.finditer(self.text)):
            if about and m.start() > about.end() and m.group(0) in ("familia", "family", "historia", "history", "musica", "music"):
                self.add_tag({"f": "family relationships", "h": "historical figure", "m": "musician"}[m.group(0)[0]], m.group(0))
                self.blank(m.start(), m.end(), theme=True)
            elif m.group(0) == "historia" and re.search(r"\b(?:una?|la|esta|su|alguna) $", self.text[:m.start()]):
                continue  # "una historia de...": a story
            else:
                self.add("include_genres", [GENRES[m.group(0)]])
                self.blank(m.start(), m.end())

    def countries(self) -> None:
        about = _ABOUT_RE.search(self.text)
        for m in list(_COUNTRY_RE.finditer(self.text)):
            if about and m.start() > about.end():
                continue  # "sobre inmigrantes mexicanos" says nothing of where it was made
            before = re.search(r"([a-z0-9]+) $", self.text[:m.start()])
            if before and before.group(1) not in FILLER:
                continue  # nor does "soldados alemanes"
            self.add("countries", COUNTRIES[m.group(0)])
            self.blank(m.start(), m.end())


_ORDER = (
    "asides", "occasions", "comparisons", "runtime", "exclusions", "movements", "awards", "platforms", "languages", "settings", "ratings", "years", "people", "credited_surname", "facts",
    "audience_and_wishes", "mood", "studios", "themes", "genres", "countries", "surname", "catalogue_tags",
)


def _spelt(text: str, known: Known, capitals: frozenset) -> str:
    """The phrase with its typos mended, towards the words the rules can read: "dirijida", "wihout", "comdia"."""
    for pattern, written in _SPOKEN:
        text = re.sub(pattern, written, text)

    def mend(m):
        word = m.group(0)
        if any(w in seen for w in (word, word.rstrip("s")) for seen in (_VOCABULARY, _TRANSLATED, known.common_words, known.tags, known.surnames, capitals)):
            return word
        return _one_typo_away(word, _KIND_WORDS) or _one_typo_away(word, _VOCABULARY) or word  # "comdia" is a comedy, not "comida"
    return re.sub(r"\b[a-z]{5,}\b", mend, text) if known.common_words else text


def _split_like(text: str, known: Known) -> Tuple[str, Optional[str], Optional[str]]:
    """`(what is asked, X, what is to be different)` for "… como X pero …"."""
    m = _LIKE_RE.search(text)
    if not m:
        return text, None, None
    left = text[:m.start()].strip()
    # "Una mujer que trabaja como espía": there a film cannot follow. It can after a pause, a "peli" or nothing.
    if left and not re.search(rf"(?:,|\b(?:algo|{_FILM}|una?|alguna|something|anything|otra|otras|mas|more|recomiendame|ver|watch|and|y|que sea|sea))$", left):
        if _read(left, known).rest:
            return text, None, None
    target, *change = _BUT_RE.split(m.group(1), maxsplit=1)
    return left.strip(" ,"), target.strip(" ,"), (change[0].strip(" ,") if change else None)


def _read(text: str, known: Known, capitals: frozenset = frozenset(), against: bool = False) -> _Reader:
    reader = _Reader(text, known, capitals, against)
    for step in _ORDER:
        getattr(reader, step)()
    reader.rest = [w for w in re.findall(r"[a-z0-9.]+", reader.text) if w not in FILLER and not (reader.tags and w in ANYONE)]
    return reader


def read_phrase(query: str, known: Optional[Known] = None, *, against: bool = False) -> Phrase:
    known = known or Known()
    words = re.findall(r"\w+", query or "")
    capitals = frozenset(fold(w) for w in words[1:] if w[0].isupper())
    asked, like, change = _split_like(_spelt(fold(query), known, capitals), known)
    r = _read(" , ".join(p for p in (asked, change) if p) if like else asked, known, capitals, against or like is not None)
    if not r.fields and not r.tags and not r.rest and not against and like is None and re.search("[a-z]", r.text):
        r.fields["open_request"] = True  # "una peli": anything will do
    if len(r.fields.get("include_genres") or []) > 1:
        r.fields["all_genres"] = True
    return Phrase(
        fields=r.fields, tags=r.tags, rest=r.rest, asked=asked if like else "", like=like, change=change, compare=r.compare,
        labels=r.labels, stranger=bool(known.common_words) and any(w not in known.common_words for w in r.rest),
        subject=re.sub(r"\s+(?=,)|^[\s,]+|[\s,]+$", "", re.sub(r"(?:\s*,\s*)+", ", ", re.sub(r"[~\s]+", " ", r.subject))),
    )


def measured_against(film, compare: Dict[str, int]) -> dict:
    """"Like this but sadder and shorter", in the fields of an intent: a step past the film, never past what exists."""
    out: dict = {}
    if (way := compare.get("runtime")) and (film.runtime or 0) > 45:
        out["max_runtime_minutes" if way < 0 else "min_runtime_minutes"] = film.runtime + 5 * way
    if (way := compare.get("year")) and film.year:
        out["year_max" if way < 0 else "year_min"] = film.year + YEAR_STEP * way
    bounds: Dict[str, float] = {}
    for axis in ("gravedad", "humanidad"):
        way, now = compare.get(axis), getattr(film, f"mood_{axis}", None)
        if way and now is not None:
            bounds[f"mood_{axis}_{'min' if way > 0 else 'max'}"] = min(now + MOOD_STEP, HI) if way > 0 else max(now - MOOD_STEP, LO)
    return {**out, "mood_bounds": bounds} if bounds else out
