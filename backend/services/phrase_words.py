"""What the words of a request mean to the catalogue: countries, platforms, genres, studios, movements and themes.

Only data. `phrase_rules` reads it. Every form is written folded (no accents, lower case); `*` stands for the endings
o/a/os/as and `+` for the endings of an adjective that ends in a consonant.
"""
import json
from pathlib import Path
from typing import Any, Dict, List

_DATA = Path(__file__).resolve().parent.parent / "data"


def _forms(spec: str) -> List[str]:
    out = []
    for w in (p.strip() for p in spec.split("|")):
        if w.endswith("*"):
            out += [w[:-1] + e for e in ("o", "a", "os", "as")]
        elif w.endswith("+"):
            out += [w[:-1] + e for e in ("", "a", "es", "as")]
        else:
            out.append(w)
    return out


def _by_form(table: Dict) -> Dict[str, Any]:
    return {form: value for value, spec in table.items() for form in _forms(spec)}


GENRES = _by_form({
    "Science Fiction": "ciencia ficcion|science fiction|sci fi|scifi|futurista|futuristas",
    "Horror": "terror|horror|miedo|terrorific*|scary|horrors|de sustos",
    "Comedy": "comedia|comedias|comedy|comedies|comic*|humor|divertid*|gracios*|para reir|para reirme|para reirnos|funny|a laugh|reirme|reir",
    "Drama": "drama|dramas|dramatic*",
    "Thriller": "thriller|thrillers|suspense|suspenso|intriga",
    "Animation": "animacion|animation|animated|dibujos|dibujos animados|animad*|cartoon|cartoons",
    "Documentary": "documental|documentales|documentary|documentaries",
    "Western": "western|westerns|del oeste|vaqueros",
    "Action": "accion|action",
    "Romance": "romance|romances|romantic*|romantic|historia de amor|historias de amor|love story|love stories|de amor|amorosa",
    "Mystery": "misterio|misterios|mystery|mysteries",
    "Crime": "crimen|crimenes|crime",
    "Fantasy": "fantasia|fantasy|fantastic*",
    "War": "guerra|belic*|war",
    "History": "historia|historic*|history|historical|de epoca|period piece|period pieces",
    "Adventure": "aventura|aventuras|adventure|adventures",
    "Music": "musica|musical|musicales|music|musicals",
    "Family": "familia|family|familiar|familiares",
})

STUDIO_GROUPS = (
    (("studio ghibli", "ghibli"), ["Studio Ghibli"]),
    (("a24",), ["A24"]),
    (("pixar",), ["Pixar", "Pixar Canada"]),
    (("walt disney", "walt disney pictures", "disney"), ["Walt Disney Pictures", "Walt Disney Animation Studios", "Walt Disney Productions", "Walt Disney Feature Animation"]),
    (("dreamworks",), ["DreamWorks Animation", "DreamWorks Pictures"]),
    (("dreamworks animation",), ["DreamWorks Animation"]),
    (("dreamworks pictures",), ["DreamWorks Pictures"]),
    (("blumhouse", "blumhouse productions"), ["Blumhouse Productions", "Blumhouse Atomic"]),
    (("warner", "warner bros", "warner bros pictures"), ["Warner Bros. Pictures", "Warner Bros. Animation"]),
    (("universal", "universal pictures"), ["Universal Pictures"]),
    (("paramount", "paramount pictures"), ["Paramount Pictures"]),
    (("studiocanal", "studio canal"), ["StudioCanal", "StudioCanal UK"]),
    (("searchlight", "fox searchlight", "fox searchlight pictures"), ["Fox Searchlight Pictures", "Searchlight Pictures"]),
    (("focus", "focus features"), ["Focus Features"]),
    (("neon",), ["NEON"]), (("miramax",), ["Miramax"]), (("toho",), ["TOHO"]),
    (("hammer", "hammer film productions"), ["Hammer Film Productions"]),
    (("shaw brothers",), ["Shaw Brothers"]), (("marvel", "marvel studios"), ["Marvel Studios"]),
    (("laika",), ["LAIKA", "LAIKA Live Action"]),
)
STUDIOS: Dict[str, List[str]] = {a: names for aliases, names in STUDIO_GROUPS for a in aliases}
# A studio by itself only after "de", "by", "from", "studio": alone they are words ("universal", "focus").
STUDIOS_AFTER_A_CUE = frozenset({"warner", "universal", "paramount", "searchlight", "focus", "neon", "hammer"})

NORDIC = ("Sweden", "Denmark", "Norway", "Finland", "Iceland")
COUNTRIES = _by_form({
    ("Germany", "West Germany", "East Germany"): "aleman+|alemania|german|germany",
    ("Italy",): "italian*|italian|italia|italy",
    ("France",): "frances+|french|francia|france",
    ("Spain",): "espanol+|spanish|espana|spain",
    ("Japan",): "japones+|japanese|japon|japan|nipon+",
    ("South Korea",): "corean*|surcorean*|korean|south korean|corea|corea del sur|korea|south korea",
    ("United States", "USA"): "american*|norteamerican*|estadounidense|estadounidenses|american|estados unidos|united states|eeuu|ee uu|usa|hollywood|hollywoodiense",
    ("United Kingdom", "UK"): "britanic*|british|ingles+|english|reino unido|inglaterra|england|united kingdom|uk|escoces+|scottish|gales+|welsh",
    ("Ireland",): "irlandes+|irish|irlanda|ireland",
    ("Mexico",): "mexican*|mejican*|mexican|mexico",
    ("Argentina",): "argentin*|argentine|argentinian",
    ("Brazil",): "brasilen*|brazilian|brasil|brazil",
    ("Chile",): "chilen*|chilean|chile",
    ("Colombia",): "colombian*|colombian|colombia",
    ("Peru",): "peruan*|peruvian|peru",
    ("Uruguay",): "uruguay*|uruguayan|uruguay",
    ("Cuba",): "cuban*|cuban|cuba",
    ("Venezuela",): "venezolan*|venezuelan|venezuela",
    ("Canada",): "canadiense|canadienses|canadian|canada",
    ("Portugal",): "portugues+|portuguese|portugal",
    ("Belgium",): "belga|belgas|belgian|belgica|belgium",
    ("Netherlands",): "holandes+|dutch|holanda|netherlands|paises bajos",
    ("Switzerland",): "suiz*|swiss|switzerland",
    ("Austria",): "austriac*|austrian|austria",
    ("Sweden",): "suec*|swedish|suecia|sweden",
    ("Denmark",): "danes+|danish|dinamarca|denmark",
    ("Norway",): "norueg*|norwegian|norway",
    ("Finland",): "finlandes+|fines+|finnish|finlandia|finland",
    ("Iceland",): "islandes+|icelandic|islandia|iceland",
    ("Poland",): "polac*|polish|polonia|poland",
    ("Czech Republic", "Czechoslovakia"): "chec*|czech|republica checa|checoslovac*|checoslovaquia|czechoslovakia|czechoslovak",
    ("Hungary",): "hungar*|hungarian|hungria|hungary",
    ("Romania",): "ruman*|romanian|rumania|romania",
    ("Bulgaria",): "bulgar*|bulgarian|bulgaria",
    ("Serbia", "Yugoslavia"): "serbi*|serbian|yugoslav*|yugoslav|yugoslavian|yugoslavia",
    ("Greece",): "grieg*|greek|grecia|greece",
    ("Turkey",): "turc*|turkish|turquia|turkey",
    ("Soviet Union",): "sovietic*|soviet|urss|ussr|union sovietica|soviet union",
    ("Russia", "Soviet Union"): "rus*|russian|rusia|russia",
    ("Ukraine",): "ucranian*|ukrainian|ucrania|ukraine",
    ("Georgia",): "georgian*|georgian",
    ("Israel",): "israeli|israelies|israel",
    ("Palestine", "Palestinian Territory", "Occupied Palestinian Territory"): "palestin*|palestinian|palestine",
    ("Lebanon",): "libanes+|lebanese|libano|lebanon",
    ("Iran",): "irani|iranies|iranian|iran|persa|persas|persian",
    ("Egypt",): "egipci*|egyptian|egipto|egypt",
    ("Morocco",): "marroqui|marroquies|moroccan|marruecos|morocco",
    ("India",): "indi*|indian|india|hindu|hindues",
    ("China",): "chin*|chinese|china",
    ("Hong Kong",): "hong kong|hongkones+",
    ("Taiwan",): "taiwanes+|taiwanese|taiwan",
    ("Thailand",): "tailandes+|thai|tailandia|thailand",
    ("Vietnam",): "vietnamita|vietnamitas|vietnamese|vietnam",
    ("Indonesia",): "indonesi*|indonesian|indonesia",
    ("Philippines",): "filipin*|filipino|filipinas|philippine|philippines",
    ("Australia",): "australian*|australian|australia",
    ("New Zealand",): "neozelandes+|nueva zelanda|new zealand",
    ("South Africa",): "sudafrican*|south african|sudafrica|south africa",
    ("Senegal",): "senegales+|senegalese|senegal",
    ("Nigeria",): "nigerian*|nigerian|nigeria",
    NORDIC: "nordic*|nordic|escandinav*|scandinavian|escandinavia|scandinavia",
    ("France", "Italy", "Spain", "Germany", "West Germany", "East Germany", "United Kingdom", "UK", "Ireland", "Portugal", "Belgium", "Netherlands", "Switzerland", "Austria",
     *NORDIC, "Poland", "Czech Republic", "Czechoslovakia", "Hungary", "Romania", "Greece", "Serbia", "Yugoslavia", "Bulgaria", "Russia", "Soviet Union", "Ukraine"): "europe*|europea|europeas|europeos|european|europa|europe",
    ("Mexico", "Argentina", "Brazil", "Chile", "Colombia", "Peru", "Uruguay", "Cuba", "Venezuela", "Bolivia", "Ecuador", "Paraguay", "Guatemala", "Costa Rica"): "latinoamerican*|sudamerican*|latin*|iberoamerican*|latin american|south american|latinoamerica|latin america",
    ("Japan", "South Korea", "China", "Hong Kong", "Taiwan", "Thailand", "Vietnam", "Indonesia", "Philippines", "India", "Iran"): "asiatic*|asian|asia",
    ("South Africa", "Senegal", "Nigeria", "Egypt", "Morocco", "Tunisia", "Algeria", "Mali", "Ethiopia", "Kenya", "Ghana", "Burkina Faso", "Chad", "Mauritania"): "african*|african",
})

LANGUAGES = _by_form({
    "es": "espanol|castellano|spanish", "en": "ingles|english", "fr": "frances|french", "de": "aleman|german", "it": "italiano|italian",
    "pt": "portugues|portuguese", "ja": "japones|japanese", "ko": "coreano|korean", "zh": "chino|mandarin|chinese", "cn": "cantones|cantonese", "ru": "ruso|russian",
    "hi": "hindi", "ar": "arabe|arabic", "sv": "sueco|swedish", "da": "danes|danish", "no": "noruego|norwegian", "fi": "fines|finnish", "nl": "holandes|neerlandes|dutch",
    "pl": "polaco|polish", "tr": "turco|turkish", "el": "griego|greek", "he": "hebreo|hebrew", "th": "tailandes|thai", "fa": "persa|farsi|persian",
    "ca": "catalan|catalana|catalanas|catalanes", "eu": "euskera|vasco|vasca|vascas|basque", "gl": "gallego|gallega|gallegas|gallegos|galician",
})
# These name a cinema as well as a language, and no country column can tell them from the rest of Spain.
LANGUAGES_THAT_ARE_A_CINEMA = frozenset({"ca", "eu", "gl"})

# Subscription ids of `movie_availability` (TMDB's). Names as people write them.
PROVIDERS = _by_form({
    (8,): "netflix", (119,): "prime video|amazon prime|amazon prime video|amazon|prime", (63,): "filmin", (337,): "disney plus",
    (1899,): "hbo max|hbo|max", (149, 2241): "movistar plus|movistar", (1773,): "skyshowtime|sky showtime", (393,): "flixole",
    (350,): "apple tv|apple tv plus|appletv", (11,): "mubi", (62,): "atresplayer|atres player", (283,): "crunchyroll",
})
# "max" and "prime" are words too: only after "en", "on", "in".
PROVIDERS_AFTER_A_CUE = frozenset({"max", "prime", "amazon", "movistar"})

# Which films (TMDB ids) won what. Written by `scripts/load_film_awards.py`.
AWARD_FILMS: Dict[str, List[int]] = json.loads((_DATA / "film_awards.json").read_text(encoding="utf-8"))
_FESTIVALS = ("cannes", "venice", "berlin", "san sebastian", "sundance", "sitges", "locarno", "annecy")
AWARD_FILMS["any festival"] = sorted({film for award in _FESTIVALS for film in AWARD_FILMS[award]})
AWARD_FILMS["any award"] = sorted({film for films in AWARD_FILMS.values() for film in films})
AWARDS = _by_form({
    "oscar": "oscar|oscars|academy award|academy awards|oscarizad*",
    "oscar best film": "best picture winner|best picture winners|best picture oscar|best picture oscars",
    "palme d'or": "palma de oro|palmas de oro|palme d or|palmes d or", "cannes": "festival de cannes|cannes film festival|cannes",
    "golden lion": "leon de oro|leones de oro|golden lion|golden lions", "venice": "festival de venecia|venice film festival|mostra de venecia|venecia|venice",
    "golden bear": "oso de oro|osos de oro|golden bear|golden bears", "berlin": "festival de berlin|berlin film festival|berlinale|berlin",
    "golden shell": "concha de oro|conchas de oro|golden shell|golden shells", "san sebastian": "festival de san sebastian|san sebastian film festival|san sebastian|zinemaldia",
    "goya": "goya|goyas|goya award|goya awards", "golden globe": "globo de oro|globos de oro|golden globe|golden globes", "bafta": "bafta|baftas|bafta award|bafta awards",
    "cesar": "cesar|cesares|cesar award|cesar awards", "european film award": "premio del cine europeo|premios del cine europeo|european film award|european film awards",
    "sundance": "festival de sundance|sundance film festival|sundance", "sitges": "festival de sitges|sitges film festival|sitges", "locarno": "leopardo de oro|golden leopard|festival de locarno|locarno film festival|locarno",
    "annecy": "festival de annecy|annecy",
    "any festival": "festivales|film festivals|festivals|festival award|festival awards|festival prize|festival|film festival|festivales de cine|festival de cine",
})
# Words with another life: a painter, a Roman, a city, a music festival. They are an award after "ganadora de", "premiada en".
AWARDS_AFTER_A_CUE = frozenset("goya|cesar|cesares|venecia|venice|berlin|san sebastian|festival|film festival|festival de cine|sitges|locarno|annecy".split("|"))
AWARD_FOR = _by_form({
    "best film": "pelicula|picture|film|movie|motion picture", "best director": "director|directora|direccion|directing", "best actor": "actor|actor protagonista|leading actor", "best actress": "actriz|actriz protagonista|actress|leading actress",
    "best supporting actor": "actor de reparto|actor secundario|supporting actor", "best supporting actress": "actriz de reparto|actriz secundaria|supporting actress",
    "best international film": "pelicula internacional|pelicula extranjera|pelicula de habla no inglesa|pelicula en lengua extranjera|international film|international feature|international feature film|foreign film|foreign language film",
    "best animated film": "pelicula de animacion|pelicula animada|animacion|animated film|animated feature|animated feature film|animated movie", "best documentary": "documental|pelicula documental|largometraje documental|documentary|documentary feature",
    "best screenplay": "guion|guion original|guion adaptado|screenplay|original screenplay|adapted screenplay|writing", "best cinematography": "fotografia|cinematography", "best score": "banda sonora|banda sonora original|musica|musica original|score|original score",
    "best visual effects": "efectos visuales|efectos especiales|efectos|visual effects|special effects",
})
# What "best film" is called where it has a name of its own.
TOP_PRIZE = {"cannes": "palme d'or", "venice": "golden lion", "berlin": "golden bear", "san sebastian": "golden shell"}


def awards_of(tmdb_id: int) -> List[str]:
    """What a film won. The top prize already says its festival, and "best film" its award."""
    won = [award for award, films in AWARD_FILMS.items() if tmdb_id in films and not award.startswith("any ")]
    return [award for award in won if TOP_PRIZE.get(award, f"{award} best film") not in won]


# Awards nobody told us who won: they are said, never guessed.
UNKNOWN_AWARDS = _by_form({
    "Feroz": "premio feroz|premios feroz", "Gaudí": "premio gaudi|premios gaudi", "Forqué": "premio forque|premios forque", "Ariel": "premio ariel|premios ariel", "Platino": "premio platino|premios platino",
    "Razzie": "razzie|razzies|golden raspberry|golden raspberries|frambuesa de oro", "Critics' Choice": "critics choice|critics choice award|critics choice awards", "Independent Spirit": "independent spirit|spirit award|spirit awards|independent spirit award|independent spirit awards",
    "David di Donatello": "david di donatello", "SAG": "sag award|sag awards",
})
# Where nobody told us what can be seen: said too, never guessed.
UNKNOWN_PLATFORMS = _by_form({
    "Criterion Channel": "criterion channel|criterion", "Shudder": "shudder", "Hulu": "hulu", "Paramount+": "paramount plus", "Peacock": "peacock", "Tubi": "tubi",
    "Rakuten TV": "rakuten tv|rakuten", "Pluto TV": "pluto tv", "Plex": "plex", "YouTube": "youtube", "RTVE Play": "rtve play|rtve",
})

# Whole currents: what they are called is a country, some years and a tag at once.
MOVEMENTS = _by_form({
    (("France",), 1958, 1973, "french new wave", None): "nouvelle vague|nueva ola francesa|french new wave",
    (("Italy",), 1942, 1957, "neorealism", None): "neorrealismo italiano|neorrealismo|italian neorealism|neorealism|neorrealista|neorrealistas",
    (("Germany",), 1919, 1933, "german expressionism", None): "expresionismo aleman|expresionismo|german expressionism|expresionista|expresionistas",
    (("Germany", "West Germany"), 1965, 1985, None, None): "nuevo cine aleman|new german cinema",
    (("Czechoslovakia",), 1960, 1970, None, None): "nueva ola checa|czech new wave",
    (("United States", "USA"), 1967, 1982, None, None): "nuevo hollywood|new hollywood",
    (("United States", "USA"), 1929, 1934, "pre-code", None): "pre code",
    (("United States", "USA"), 1970, 1979, "blaxploitation cinema", None): "blaxploitation",
    (("Mexico",), 1936, 1959, None, None): "cine de oro mexicano|epoca de oro del cine mexicano|golden age of mexican cinema|mexican golden age",
    (("Brazil",), 1960, 1972, None, None): "cinema novo",
    (None, None, None, "detective", "Crime"): "policiaco|policiaca|policiacos|policiacas|policial|policiales|detective story|detective stories|police procedural|police procedurals",
    (NORDIC, None, None, "detective", "Crime"): "nordic noir|noir nordico|policiaco nordico|policiacos nordicos|policiaca nordica|policiacas nordicas|thriller nordico|thrillers nordicos",
    (("Japan",), None, None, None, "Horror"): "j horror|jhorror|terror japones|japanese horror",
    (("South Korea",), None, None, None, "Horror"): "k horror|terror coreano|korean horror",
    (("Japan",), None, None, None, "Animation"): "anime|animes",
    (("India",), None, None, None, None): "bollywood",
    (None, None, None, "spaghetti western", "Western"): "spaghetti western|spaghetti westerns|espagueti western|chorizo western",
})

# A film either has it or it does not, and the catalogue knows: these filter. The key is what the reader is shown.
FACTS: Dict[str, List[str]] = {
    "silent film": ["silent film"],
    "black and white": ["black and white"],
    "woman director": ["woman director"],
    "based on true story": ["based on true story", "based on memoir or autobiography", "true crime", "based on real person"],
    "based on novel": ["based on novel or book", "based on young adult novel", "based on children's book", "based on short story"],
    "based on comic": ["based on comic", "based on graphic novel", "based on manga"],
    "based on video game": ["based on video game"],
    "remake": ["remake", "live action remake"],
    "stop motion": ["stop motion", "claymation"],
    "christmas": ["christmas", "santa claus", "christmas eve"],
    "superhero": ["superhero", "superhero team", "super power"],
    "lgbt": ["lgbt", "gay theme", "lesbian relationship", "male homosexuality", "transgender", "lesbian", "queer"],
}
FACT_WORDS = _by_form({
    "silent film": "cine mudo|mudo|muda|mudas|mudos|silent film|silent films|silent movie|silent movies|silent cinema|silent era|silent",
    "black and white": "en blanco y negro|blanco y negro|in black and white|black and white|b n|byn|b w|b and w",
    "woman director": "dirigid* por mujeres|dirigid* por una mujer|dirigid* por mujer|hech* por mujeres|de directoras|directoras|directora|de mujeres directoras|mujeres directoras|directed by women|directed by a woman|made by women|by women directors|by female directors|female directors|female director|women directors|woman director|female directed",
    "based on true story": "basad* en hechos reales|basad* en un hecho real|basad* en una historia real|hechos reales|historia real|historias reales|caso real|casos reales|based on a true story|based on true stories|based on true events|based on real events|true story|true stories|real events|true crime",
    "based on novel": "basad* en una novela|basad* en novelas|basad* en un libro|basad* en libros|adaptacion literaria|adaptaciones literarias|adaptacion de una novela|adaptaciones de novelas|adaptaciones de libros|based on a novel|based on novels|based on a book|based on books|book adaptation|book adaptations|literary adaptation|literary adaptations",
    "based on comic": "basad* en un comic|basad* en comics|adaptaciones de comics|de comic|based on a comic|based on comics|comic book movies|comic book movie|based on a manga",
    "based on video game": "basad* en un videojuego|basad* en videojuegos|adaptaciones de videojuegos|based on a video game|based on video games|video game adaptation|video game adaptations",
    "remake": "remake|remakes",
    "stop motion": "stop motion|claymation|plastilina|con plastilina",
    "christmas": "navidad|navide+|navideno|navidena|navidenos|navidenas|de navidad|christmas|xmas",
    "superhero": "superheroe|superheroes|superhero|superheroes de comic|super heroes",
    "lgbt": "lgbt|lgtb|lgtbi|lgbtq|lgtbiq|gay|gays|queer|lesbic*|lesbian|lesbianas|lesbiana|homosexual|homosexuales|trans|transgender",
})
for _form in [f for f in FACT_WORDS if f.startswith(("basad* ", "dirigid* ", "hech* "))]:
    _value = FACT_WORDS.pop(_form)
    for _end in ("o", "a", "os", "as"):
        FACT_WORDS[_form.replace("* ", f"{_end} ", 1)] = _value

# Where or when it happens, when the request says so ("ambientada en", "set in"): TMDB tags, shown as they are.
PLACES = _by_form({
    "new york city": "nueva york|new york|ny|nyc|manhattan|brooklyn", "paris, france": "paris", "london, england": "londres|london", "tokyo, japan": "tokio|tokyo",
    "los angeles, california": "los angeles|la ciudad de los angeles", "rome, italy": "roma|rome", "berlin, germany": "berlin", "madrid, spain": "madrid", "barcelona, spain": "barcelona",
    "chicago, illinois": "chicago", "san francisco, california": "san francisco", "boston, massachusetts": "boston", "new orleans, louisiana": "nueva orleans|new orleans",
    "las vegas": "las vegas", "venice, italy": "venecia|venice", "vienna, austria": "viena|vienna", "hollywood": "hollywood", "texas": "texas", "alaska": "alaska",
    "africa": "africa",
})
SETTING_PERIODS = _by_form({
    "world war ii": "la segunda guerra mundial|segunda guerra mundial|la ii guerra mundial|ii guerra mundial|world war ii|world war 2|world war two|ww2|wwii|the second world war|second world war",
    "world war i": "la primera guerra mundial|primera guerra mundial|la i guerra mundial|world war i|world war 1|ww1|wwi|the first world war|first world war",
    "spanish civil war (1936-39)": "la guerra civil espanola|guerra civil espanola|la guerra civil|spanish civil war|the spanish civil war",
    "vietnam war": "la guerra de vietnam|guerra de vietnam|vietnam war|the vietnam war", "cold war": "la guerra fria|guerra fria|cold war|the cold war",
    "korean war (1950-53)": "la guerra de corea|guerra de corea|korean war|the korean war", "american civil war": "la guerra de secesion|guerra de secesion|la guerra civil americana|guerra civil americana|american civil war|the american civil war",
    "iraq war": "la guerra de irak|guerra de irak|iraq war|the iraq war", "gulf war": "la guerra del golfo|guerra del golfo|gulf war|the gulf war",
    "19th century": "el siglo xix|siglo xix|19th century|the 19th century", "18th century": "el siglo xviii|siglo xviii|18th century|the 18th century",
    "17th century": "el siglo xvii|siglo xvii|17th century|the 17th century", "middle ages (476-1453)": "la edad media|edad media|medieval|medievales|middle ages|the middle ages",
    "ancient rome": "la antigua roma|antigua roma|ancient rome|romanos", "ancient greece": "la antigua grecia|antigua grecia|ancient greece",
})

# The catalogue's tags are English, the reader's words often are not: the 5,300 most used, translated by a model (Gemini,
# December 2026) and reviewed, as "tag": "form|form". It is a translation, so a wrong one is corrected there, by hand.
TAGS_ES = _by_form(json.loads((_DATA / "tags_es.json").read_text(encoding="utf-8")))

# Themes written by hand, in both languages. They go first: "duelo" is grief, not a duel, and "robo" a heist.
THEMES: Dict[str, str] = _by_form({
    "tragic": "tragic*|tragedia|tragedias|tragic|tragedy|tragedies|acaba mal|acaban mal|acabe mal|termina mal|terminan mal|final triste|finales tristes|ends badly|end badly|sad ending|sad endings", "shootout": "tiroteo|tiroteos|shootout|shootouts|gunfight|gunfights", "hotel": "hotel|hoteles|hotels", "hospital": "hospital|hospitales|hospitals", "space": "espacio|space|outer space", "independent film": "indie|indies|independiente|independientes|independent",
    "north korea": "corea del norte|norcorean*|north korea|north korean|north koreans",  # a subject: the catalogue has no film made there
    "doll": "muneca|munecas|muneco|munecos|doll|dolls",
    "animal death": "animals dying|animal deaths|dead animals|animales muertos|animales que mueran|mueran animales|the dog dies|muera el perro",
    "grief": "duelo|luto|perdida de un ser querido|perder a alguien|grief|mourning|perdida|bereavement", "loneliness": "soledad|loneliness|sentirse solo|sentirse sola|solitud",
    "heist": "atraco|atracos|atracador|atracadores|robo|robos|heist|heists|golpe perfecto|golpes", "bank robbery": "robo de un banco|robo a un banco|robos de bancos|bank robbery|bank robberies|bank heist",
    "zombie": "zombi|zombis|zombie|zombies|muertos vivientes|undead", "found footage": "metraje encontrado|found footage|camara en mano", "courtroom": "juicio|juicios|tribunal|tribunales|judicial|judiciales|courtroom|courtrooms|courtroom drama|courtroom dramas|trial|trials|legal drama",
    "lawyer": "abogado|abogados|abogada|abogadas|lawyer|lawyers", "sister sister relationship": "hermanas|sisters", "brother brother relationship": "hermanos|brothers", "sibling relationship": "siblings",
    "journalist": "periodista|periodistas|reportero|reporteros|periodismo|journalist|journalists|journalism|reporters", "ghost": "fantasma|fantasmas|espectros|ghost|ghosts", "vampire": "vampiro|vampiros|vampira|vampiras|vampire|vampires",
    "werewolf": "hombre lobo|hombres lobo|licantropos|werewolf|werewolves", "witch": "bruja|brujas|brujeria|witch|witches|witchcraft", "demonic possession": "posesion|posesiones|posesion demoniaca|endemoniad*|demonic possession|possession",
    "exorcism": "exorcismo|exorcismos|exorcism|exorcisms", "haunted house": "casa encantada|casas encantadas|haunted house|haunted houses", "isolated house": "casa aislada|casas aisladas|isolated house|remote house|secluded house|cabana en el bosque|cabin in the woods",
    "serial killer": "asesino en serie|asesinos en serie|asesina en serie|psicopata|psicopatas|serial killer|serial killers", "slasher": "slasher|slashers", "giallo": "giallo|giallos|gialli", "body horror": "body horror|horror corporal|terror corporal",
    "folk horror": "folk horror|terror folclorico|terror rural", "psychological horror": "terror psicologico|horror psicologico|psychological horror", "psychological thriller": "psicothriller|psicothrillers|thriller psicologico|thrillers psicologicos|psychological thriller|psychological thrillers|psicologic*",
    "supernatural": "sobrenatural|sobrenaturales|paranormal|paranormales|supernatural", "monster": "monstruo|monstruos|monster|monsters", "kaiju": "kaiju|monstruos gigantes|giant monsters", "gore": "gore|sangriento|sangrienta|sangrientas|sangrientos|sangre|gory|bloody|blood",
    "violence": "violencia|violent*|violence|violent", "torture": "tortura|torturas|torture", "cannibal": "canibal|canibales|canibalismo|cannibal|cannibals|cannibalism", "dinosaur": "dinosaurio|dinosaurios|dinosaur|dinosaurs", "shark": "tiburon|tiburones|shark|sharks",
    "alien": "extraterrestre|extraterrestres|alienigena|alienigenas|marcianos|aliens|alien", "alien invasion": "invasion extraterrestre|invasion alienigena|invasiones extraterrestres|alien invasion", "robot": "robot|robots", "android": "androide|androides|android|androids", "artificial intelligence (a.i.)": "inteligencia artificial|ia|artificial intelligence|ai",
    "adult animation": "animacion para adultos|dibujos para adultos|dibujos animados para adultos|adult animation|animation for adults",
    "time travel": "viajes en el tiempo|viaje en el tiempo|viajar en el tiempo|viajeros del tiempo|time travel|time travelling|time traveling", "time loop": "bucle temporal|bucles temporales|bucle|revive el mismo dia|mismo dia una y otra vez|el mismo dia|time loop|time loops|relives the same day|same day over and over|the same day",
    "space travel": "viajes espaciales|viaje espacial|naves espaciales|space travel|astronauta|astronautas|astronauts", "dystopia": "distopia|distopias|distopic*|dystopia|dystopian|dystopias", "post-apocalyptic future": "postapocaliptic*|posapocaliptic*|post apocaliptic*|post apocalyptic|postapocalyptic", "apocalypse": "apocalipsis|fin del mundo|apocaliptic*|end of the world|apocalypse|apocalyptic",
    "cyberpunk": "cyberpunk|ciberpunk", "steampunk": "steampunk", "virtual reality": "realidad virtual|virtual reality", "parallel world": "universos paralelos|universo paralelo|multiverso|multiversos|parallel universe|parallel universes|multiverse", "space opera": "space opera|opera espacial",
    "epic": "epica|epicas|epico|epicos|epic|epics", "cine quinqui": "quinqui|quinquis|quinki|quinkis|kinki", "spy": "espia|espias|espionaje|spy|spies|espionage", "hitman": "sicario|sicarios|asesino a sueldo|asesinos a sueldo|hitman|hitmen", "mafia": "mafia|mafias|mafios*|mob|mobster|mobsters", "irish mob": "mafia irlandesa|irish mob|irish mafia", "gangster": "gangster|gangsters|ganster|gansters", "yakuza": "yakuza|yakuzas", "drug dealer": "narcos|narco|narcotrafico|narcotraficantes|drug dealer|drug dealers|drug trafficking|cartel|carteles", "drug addiction": "drogas|drogadiccion|adiccion|adicciones|drogadict*|drugs|addiction|drug addiction|heroina",
    "alcoholism": "alcoholismo|alcoholic*|alcoholism|alcoholic|alcoholics", "detective": "detective|detectives|investigacion|investigaciones", "police corruption": "policias corruptos|corrupcion policial|policia corrupto|corrupt cops|police corruption", "corruption": "corrupcion|corruption", "undercover": "infiltrado|infiltrados|undercover", "kidnapping": "secuestro|secuestros|secuestrad*|kidnapping|kidnap|kidnapped",
    "prison": "carcel|carceles|prision|carcelari*|prison|prisons|jail", "prison escape": "fuga de la carcel|fuga de presos|fugas|fuga|prison escape|prison break", "revenge": "venganza|venganzas|vengar|revenge|vengeance", "conspiracy": "conspiracion|conspiraciones|conspiranoic*|conspiracy|conspiracies", "hostage": "rehenes|rehen|hostage|hostages", "whodunit": "quien es el asesino|quien lo hizo|whodunit|whodunnit|whodunits|agatha christie",
    "film noir": "cine negro|noir|film noir|noirs", "neo-noir": "neo noir|neonoir|neon noir|noir de neon", "femme fatale": "femme fatale|mujer fatal", "con man": "estafa|estafas|estafador|estafadores|timadores|con man|con men|con artist|con artists|scam|scams",
    "samurai": "samurai|samurais", "ninja": "ninja|ninjas", "martial arts": "artes marciales|martial arts", "kung fu": "kung fu|kungfu", "wuxia": "wuxia", "sword fight": "espadachines|espadas|esgrima|sword fights|swordsmen", "pirate": "pirata|piratas|pirate|pirates", "treasure hunt": "tesoro|tesoros|busqueda del tesoro|treasure hunt|treasure",
    "boxing": "boxeo|boxeador|boxeadores|boxeadora|boxing|boxer|boxers", "football (soccer)": "futbol|futbolistas|soccer|football", "american football": "futbol americano|american football", "basketball": "baloncesto|basketball", "sports": "deporte|deportes|deportiv*|sports|sport", "car race": "carreras de coches|coches|carreras|car racing|car races|racing|cars", "chess": "ajedrez|chess", "poker": "poker|poquer", "gambling": "juego y apuestas|apuestas|ludopatia|gambling", "surfing": "surf|surfing|surfistas",
    "road trip": "road movie|road movies|viaje por carretera|viajes por carretera|carretera|road trip|road trips", "survival": "supervivencia|sobrevivir|survival", "shipwreck": "naufragio|naufragios|naufrago|naufragos|shipwreck|castaway|castaways", "submarine": "submarino|submarinos|submarine|submarines", "airplane": "avion|aviones|airplane|airplanes|plane|planes", "train": "tren|trenes|train|trains", "disaster": "catastrofe|catastrofes|desastre|desastres|disaster|disasters", "mountain": "montana|montanas|alpinismo|escalada|mountain|mountains|climbing", "sea": "el mar|sea",
    "coming of age": "paso a la madurez|hacerse mayor|hacerse adulto|madurar|crecer|coming of age", "teenager": "adolescente|adolescentes|adolescencia|teenager|teenagers|teen|teens|adolescence", "high school": "instituto|institutos|high school", "childhood": "infancia|ninez|childhood", "first love": "primer amor|first love", "summer": "verano|veranos|summer|veranieg*", "friendship": "amistad|amigos|amigas|friendship|friends", "female friendship": "amistad entre mujeres|amistad femenina|female friendship|friendship between women|friendship among women", "bullying": "acoso escolar|bullying",
    "love triangle": "triangulo amoroso|love triangle", "infidelity": "infidelidad|infidelidades|adulterio|cuernos|infiel|infidelity|adultery|affair|affairs|cheating", "divorce": "divorcio|divorcios|divorce", "breakup": "ruptura|rupturas|desamor|breakup|breakups|heartbreak", "marriage crisis": "crisis de pareja|crisis matrimonial|matrimonio en crisis|marriage crisis", "wedding": "boda|bodas|wedding|weddings", "romcom": "comedia romantica|comedias romanticas|romcom|romcoms|rom com|rom coms|romantic comedy|romantic comedies", "forbidden love": "amor prohibido|amores prohibidos|amor imposible|amores imposibles|forbidden love|impossible love", "unrequited love": "amor no correspondido|unrequited love",
    "dysfunctional family": "familia disfuncional|familias disfuncionales|dysfunctional family|dysfunctional families", "family relationships": "relaciones familiares|family relationships", "mother daughter relationship": "madre e hija|madres e hijas|mother and daughter|mothers and daughters|mother daughter", "father son relationship": "padre e hijo|padres e hijos|father and son|fathers and sons|father son", "motherhood": "maternidad|motherhood", "pregnancy": "embarazo|embarazos|embarazada|pregnancy|pregnant", "orphan": "huerfano|huerfanos|huerfana|orfanato|orphan|orphans|orphanage", "adoption": "adopcion|adoption", "old age": "vejez|hacerse viejo|hacerse vieja|envejecer|growing old|getting old|grow old|ancianos|ancianidad|tercera edad|old age|ageing|aging|elderly",
    "suicide": "suicidio|suicidios|suicide", "terminal illness": "enfermedad terminal|enfermedad|enfermedades|terminal illness|illness", "cancer": "cancer", "mental illness": "enfermedad mental|enfermedades mentales|salud mental|mental illness|mental health", "madness": "locura|demencia|madness|insanity", "depression": "depresion|depression", "amnesia": "amnesia|perdida de memoria|memory loss", "dementia": "alzheimer|dementia", "psychiatric hospital": "manicomio|manicomios|psiquiatrico|psychiatric hospital|asylum", "trauma": "trauma|traumas", "disability": "discapacidad|discapacitad*|disability|disabled", "blindness": "ciego|ciegos|ciega|ceguera|blind|blindness", "deaf": "sordo|sordos|sorda|sordera|deaf|deafness",
    "racism": "racismo|racista|racismo en estados unidos|racism", "immigrant": "inmigrante|inmigrantes|inmigracion|migrantes|immigrant|immigrants|immigration", "poverty": "pobreza|pobres|poverty", "class differences": "lucha de clases|clases sociales|diferencias de clase|class struggle|class differences|class warfare", "working class": "clase obrera|clase trabajadora|obreros|trabajadores|working class", "feminism": "feminismo|feminist*|feminism|feminist", "politics": "politica|politico|politicos|politicas|politics|political", "dictatorship": "dictadura|dictaduras|dictador|dictatorship|dictator", "revolution": "revolucion|revoluciones|revolution", "terrorism": "terrorismo|terroristas|terrorism|terrorists", "slavery": "esclavitud|esclavos|slavery", "holocaust (shoah)": "holocausto|campos de concentracion|holocaust|concentration camp|concentration camps", "nazi": "nazi|nazis|nazismo", "capitalism": "capitalismo|capitalism", "religion": "religion|religios*|religious|fe|faith", "priest": "cura|curas|sacerdote|sacerdotes|priest|priests", "nun": "monja|monjas|convento|nun|nuns|convent", "cult": "secta|sectas|cults|a cult", "death penalty": "pena de muerte|corredor de la muerte|death penalty|death row",
    "filmmaking": "cine dentro del cine|rodaje de una pelicula|cineastas|hacer cine|filmmaking|filmmakers|movies about movies|films about films|movies about making movies", "theater": "teatro|theater|theatre", "dance": "baile|bailar|danza|bailarina|bailarinas|bailarin|ballet|dance|dancing|dancers", "musician": "musico|musicos|musicians|musician|bandas de musica|banda de rock|bands", "jazz": "jazz", "rock 'n' roll": "rock|rock and roll|rock n roll", "punk rock": "punk", "hip-hop": "hip hop|rap", "concert": "concierto|conciertos|concert|concerts", "pianist": "pianista|pianistas|piano|pianist|pianists", "painter": "pintor|pintores|pintora|pintura|painter|painters", "writer": "escritor|escritores|escritora|escritoras|novelista|writer|writers|novelists", "photographer": "fotografo|fotografos|fotografa|photographer|photographers", "artist": "artista|artistas|artist|artists", "biography": "biografia|biografias|biografic*|biopic|biopics|biographical",
    "cooking": "cocina|cocinero|cocineros|chef|chefs|gastronomia|cooking|cook|food|comida", "restaurant": "restaurante|restaurantes|restaurant|restaurants", "teacher": "profesor|profesores|profesora|maestro de escuela|teacher|teachers", "doctor": "medico|medicos|doctor|doctors", "small town": "pueblo|pueblos|pueblo pequeno|small town|small towns", "countryside": "campo|vida rural|rural|countryside", "nature": "naturaleza|nature", "animals": "animales|animals", "dog": "perro|perros|dog|dogs", "cat": "gato|gatos|cat|cats", "horse": "caballo|caballos|horse|horses", "snow": "nieve|snow", "island": "isla|islas|island|islands", "desert": "desierto|desert", "jungle": "selva|jungla|jungle",
    "surrealism": "surrealista|surrealistas|surrealismo|onirica|oniricas|onirico|surreal|surrealism|surrealist|dreamlike|rara|raras|raro|raros|extrana|extranas|extrano|bizarra|bizarras|weird|strange|bizarre", "absurd": "absurdo|absurda|absurd|absurdist", "dark comedy": "comedia negra|comedias negras|humor negro|dark humor|dark humour|black humor|black humour|dark comedy|dark comedies|black comedy|black comedies", "satire": "satira|satiras|satiric*|satire|satires|satirical", "parody": "parodia|parodias|parody|parodies|spoof|spoofs", "mockumentary": "falso documental|falsos documentales|mockumentary|mockumentaries", "slapstick comedy": "slapstick|humor fisico", "screwball comedy": "screwball|screwball comedy|screwball comedies", "buddy comedy": "buddy movie|buddy movies|buddy comedy", "teen movie": "comedia adolescente|comedias adolescentes|teen movie|teen movies", "sex comedy": "comedia sexual|sex comedy", "eroticism": "erotic*|erotic|eroticism|sensual|sexo|sex", "sexuality": "sexualidad|sexuality",
    "fairy tale": "cuento de hadas|cuentos de hadas|fairy tale|fairy tales", "magic": "magia|magos|magic|wizards", "dragon": "dragon|dragones|dragons", "mythology": "mitologia|mythology", "sword and sorcery": "espada y brujeria|sword and sorcery", "princess": "princesa|princesas|princess|princesses", "circus": "circo|circus", "carnival": "feria|carnaval|carnival", "existentialism": "existencial|existenciales|existencialista|existencialismo|existential|existentialism", "philosophical": "filosofica|filosoficas|filosofico|filosofia|philosophical|philosophy", "nonlinear timeline": "no lineal|narrativa no lineal|nonlinear|non linear", "plot twist": "giro final|giros de guion|giro inesperado|plot twist|plot twists|final twist|twist ending|twist endings", "anthology": "antologia|varias historias|historias cruzadas|vidas cruzadas|anthology|anthologies", "one night": "en una noche|una sola noche|transcurre en una noche|over one night|in one night", "single location": "una sola localizacion|un solo lugar|un unico escenario|single location|one location", "memory": "recuerdos|la memoria|memories", "obsession": "obsesion|obsesiones|obsesiv*|obsession|obsessive", "jealousy": "celos|jealousy", "paranoia": "paranoia|paranoic*|paranoid", "guilt": "culpa|remordimiento|guilt", "redemption": "redencion|redemption", "stalker": "acosador|acoso|stalker|stalkers|stalking", "home invasion": "asalto a una casa|home invasion", "doppelgänger": "doble|dobles|dopelganger|doppelganger|doppelgangers", "twins": "gemelos|gemelas|gemelo|twins",
    "video game": "videojuego|videojuegos|video game|video games", "computer": "hacker|hackers|informatica", "social media": "redes sociales|social media|influencers", "money": "dinero|money", "wall street": "wall street|bolsa|finanzas|finance", "business": "empresa|empresas|business", "lgbt": "homosexualidad|homosexuality", "aids": "sida|aids", "immortality": "inmortalidad|inmortales|immortality|immortal", "invisibility": "invisible|invisibles|invisibility", "clone": "clon|clones|clonacion|cloning", "virus": "virus|pandemia|pandemias|epidemia|epidemic|pandemic", "nuclear war": "guerra nuclear|bomba atomica|nuclear war|atomic bomb", "journey": "viaje|viajes|journey|journeys|travel", "vacation": "vacaciones|vacation|holidays", "halloween": "halloween", "new year's eve": "nochevieja|new year|new year s eve", "b movie": "serie b|b movie|b movies|b series",
})

# What an exclusion looks for beyond the tag itself: a film "sin fantasmas" with "haunted" in its text has them.
ALSO_EXCLUDES = {
    "animal death": ["animal death", "death of animal", "dog dies", "death of dog", "animal cruelty"],
    "ghost": ["ghost", "haunt", "poltergeist", "supernatural"], "gore": ["gore", "splatter"], "supernatural": ["supernatural", "paranormal", "ghost"], "zombie": ["zombie", "undead"],
    "superhero": ["superhero", "super power"], "christmas": ["christmas", "santa claus"], "violence": ["violence", "brutality", "gore"], "rape": ["rape", "sexual abuse", "sexual assault"],
    "lgbt": ["lgbt"], "animals": ["animal"], "eroticism": ["erotic", "sex"], "musical": ["musical"],
}

FILLER = frozenset("""
de del la las lo los el en un una unos unas al a o y e ni que con para por se su sus mi mis me te tu nos les es son sea sean ser esta este esto estas estos hay haya ha muy mas menos mucho mucha muchos muchas tan bien pero
peli pelis pelicula peliculas cine film films movie movies cinema filme filmes flick flicks titulo titulos largometraje largometrajes cinta cintas
quiero queremos busco buscamos buscando ver verla ponme dame dime recomienda recomiendame recomiendanos recomendacion recomendaciones sugiere sugiereme necesito apetece apeteceme gustaria encantaria quisiera algo alguna algunas algun alguno algunos
trate tratan trata traten vaya va hable hablen habla hablan cuente cuenten salga salgan sale salen aparezca tenga tengan tiene tienen sobre acerca tematica tema temas tipo estilo genero historia
hoy noche tarde esta manana finde fin semana ahora favor porfa gracias hola oye puedes podrias
anos ano epoca decada decadas decade decades year years era eras studio studios estudio estudios productora productoras protagonizada protagonizadas protagonizado interpretada interpretadas actor actriz actores actrices reparto dirigida dirigidas dirigido director directores
buena buenas bueno buenos buen good great nice solid interesante interesantes cosa cosas
the of and or an from by with in on at to for is are be that which who whose it its this these those some any my me i we you your us about around where when there has have having made
want wanna looking look find show give recommend recommendation recommendations suggest something anything watch watching see tonight today please hi hey need feel feeling like would love
starring stars featuring directed made set story stories based themed theme themes kind sort type style really very quite pretty more less just not lots lot than
rato gone wrong sale mal night evening afternoon morning weekend all rainy lazy
lunes martes miercoles jueves viernes sabado domingo monday tuesday wednesday thursday friday saturday sunday
""".split())
# Who it is about, when nothing else is said of them: they do not hold back a request whose theme is known.
ANYONE = frozenset("""
hombre hombres mujer mujeres tio tia tipos chico chica chicos chicas persona personas gente alguien pareja parejas grupo uno dos tres
man men woman women guy guys girl girls boy boys person people someone couple couples group one two three their his her own
""".split())
