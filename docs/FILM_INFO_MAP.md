# Mapa: qué se enseña de una película y dónde

Antes de cambiar un dato, un formato o un texto que hable de una película, busca aquí en qué
pantallas sale. Describe el **código tal y como está** (revisado el 2026-12-25). Cita símbolos y
ficheros, nunca números de línea.

Si un cambio añade, quita o reescribe un dato en una pantalla, su fila se actualiza en el mismo commit.

## 1. Cada dato: de dónde sale y cómo se escribe

Cada dato tiene una sola función que lo escribe. Una pantalla nueva la usa; no repite el formato.

| Dato | Campo de la API | Cómo se escribe | Quién le da formato |
| :--- | :--- | :--- | :--- |
| Título | `title`, `title_es` | En español, `title_es` si existe (el de España; vacío = España usa `title`) | `localizedTitle` (un elemento) o `useLocalFields` (la respuesta entera), nunca `x.title` a pelo |
| Sinopsis | `overview`, `overview_es` | Igual que el título | `localizedOverview` o `useLocalFields` |
| Lema | `tagline`, `tagline_es` | Entre comillas, cada uno en su idioma: sin lema en español, no sale ninguno | — |
| Géneros | `genres` | Traducidos; el valor en inglés es el que usan los filtros | `genreLabel` |
| Dirección | `directors` | Todos los nombres: «Joel Coen y Ethan Coen». En QuickLook y ficha, cada uno lleva a su página | `joinNames`; con enlaces, `People` (`film-parts.tsx`) |
| Guion, música, fotografía | `writers`, `composers`, `cinematographers` | Hasta tres nombres, con enlace a su página en ese oficio | `People` |
| País | `countries` | En el idioma de quien lee, hasta tres y «+1». Los que ya no existen están en `country.*` | `countriesLabel` |
| Título original | `original_title` | Sólo si no es el que ya encabeza la ficha | — |
| Premios | `oscar_wins`, `awards` | «3 Óscar: mejor película, actor y guion · BAFTA». Si no constan todas las categorías, «entre ellos» | `Awards` (`movie-dossier.tsx`); la lista, `awards_of` (`phrase_words.py`) |
| Saga | `saga` | Las de su colección, por año, sólo si hay dos o más | `Saga` (`movie-dossier.tsx`) |
| Duración | `runtime` | `2h 13m`. `0` significa «no se sabe» y no escribe nada | `fmtRuntime` |
| Calidad Q | `vectorbox_score` | `Q78`, sobre 100; amarilla desde 90; vacía si es nula o 0 | `QBadge`, `roundedQ` |
| Letterboxd | `letterboxd_rating` | `4,2/5`; pesa el 40 % del Q | `Ratings`, `fmtScore` |
| IMDb | `imdb_rating` | `8,4/10`; 25 % | `Ratings`, `fmtScore` |
| Metacritic | `metacritic_rating` | `83/100`; 20 % | `Ratings`, `fmtScore` |
| TMDB | `vote_average` | `7,9/10`, sólo en el desglose y en primeros pasos; 15 % | `fmtScore` |
| Tu nota | `user_state` | `4,5★`: la estrella es sólo para ella. Se pone en la ficha; «quitar» sólo sale si la marca se hizo aquí (`from_app`), porque una de Letterboxd volvería con la siguiente importación | `StarRating` |
| Parecido | `similarity_score`, `score` | `88 %`, siempre en la escala 60–99, donde 60 es «sin relación» | `normalize_film_similarity_score` (`utils/scoring.py`) y `fmtPct` |
| Distancia | `d` | `d 0.31` = 1 − coseno, sólo en las vecinas del desglose | — |
| Estreno | contribuidor `upcoming`: `release_date`, `region`, `out_in` | «estreno 25 dic»; de otro país, «EE. UU. 25 dic»; a más de 300 días, mes y año | `releaseText`; lo decide `movie_factory.upcoming_release` |
| Salida | contribuidor `leaving_soon` | «3 días en filmin» | `releaseText` |
| Motivo | `contributors`, `/why`, o el de la pantalla de origen | Una frase con un hecho comprobable | `FilmReason` y `Sentence`; textos en `reason.*` |
| Plataformas | `streaming_providers` | En minúsculas, en el orden de TMDB, con «vía JustWatch» donde salgan (obligatorio) | `Providers` |

Los pesos del Q están en `services/omdb_client.py`; esta tabla sólo los cita.

**Reglas**
- **Una nota externa va con su base** (`4,2/5`, `8,4/10`): un 4 y un 8 juntos parecen la misma escala.
  `★` es sólo la nota de quien usa la app.
- **`streaming_providers` nulo es «no se pudo saber»**; una lista vacía es «en ninguna suscripción». Sólo
  la segunda se dice.
- **Una película que aún no se ha estrenado en ningún sitio** (`isUnreleased`) no lleva Q ni notas, y no se
  puede marcar como vista. Si ya está en otro país (`out_in`), sí.
- **El motivo no cita una película mal puntuada ni una lejana.** Sale de `anchors`, nunca de `neighbors`: lo que
  gustó, en toda la biblioteca, y sólo si está más cerca que dos películas al azar (`FILM_NOISE_TOP`). Sin
  ninguna, se dice que nada de lo que gustó se le parece mucho.

## 2. Cada pantalla: qué enseña y qué hace un clic

La **tarjeta** es una sola, `components/ui/movie-card.tsx`: póster con la Q arriba a la derecha y el aviso
de estreno o salida arriba a la izquierda, tira con año y duración, y título en dos líneas. En `hover`,
una barra con guardar, «ya la he visto» y «no me interesa»; en pantalla táctil no existe.

| Pantalla | Fichero | Datos | Al pulsar |
| :--- | :--- | :--- | :--- |
| Feed, `/explore` | `movie-carousel.tsx` | Tarjeta | QuickLook |
| Watchlist | `watchlist-view.tsx` | Tarjeta | QuickLook |
| Portada | `landing.tsx` | Tarjeta; las primeras vienen en el HTML del servidor (`lib/server.ts`) | QuickLook |
| Persona (`/director`, `/actor`, `/writer`, `/composer`, `/cinematographer`) | `app/(app)/[role]/[name]/page.tsx`, `person-page.tsx` | Tarjeta, con filtros por tipo; sus otros oficios, con quién repite, Q media de sus largos, vistas y pendientes. El reparto guarda ocho nombres por película | QuickLook, o la página de la otra persona |
| Parecidas de la ficha | `movie-dossier.tsx` | Tarjeta | QuickLook |
| Hero del feed (desde 1024 px) | `feed-hero.tsx` | Q, título, año, duración, géneros, dirección, motivo, sinopsis, plataformas | QuickLook |
| QuickLook | `quick-look.tsx` | Ver §3 | Ficha, director, actor o Letterboxd |
| Ficha | `movie-dossier.tsx` | Todo lo de §1; el motivo, sólo si no la has visto | Personas, saga o `/why`; puntuar, vista, «no me interesa» y deshacer |
| Desglose | `app/(app)/why/[id]/page.tsx`, `why-breakdown.tsx` | Señales, vecinas con `d`, clúster y las cuatro notas con su peso real | QuickLook |
| Similares | `more-like-this.tsx` | Año, % con tu mezcla, Q | QuickLook |
| Magic Box, por descripción o título | `magic-box.tsx`, `magic-box-results.tsx` | Año, duración, Q; dirección en el modo título | QuickLook |
| Grupo | `group-vibe-picker.tsx` | Año, duración, dos plataformas, quién la tiene en su lista, % previsto, Q | QuickLook |
| Mapa | `app/(app)/space/page.tsx`, `lib/space-canvas.ts` | Año, clúster, estado, Q | QuickLook |
| Perfil | `app/(app)/you/page.tsx` | Tu nota | QuickLook |
| Estadísticas | `app/(app)/stats/page.tsx` | Año, diferencia con IMDb, repeticiones | QuickLook |
| Primeros pasos | `app/onboarding/page.tsx`, `onboarding/onboarding-parts.tsx` | Q, año, duración, nota de TMDB, géneros, sinopsis | QuickLook; puntuar, con sus botones |
| Descartadas | `settings-view.tsx` | Año | QuickLook; «deshacer» aparte |
| Vistas en la web | `web-watches-panel.tsx` | Año | QuickLook |
| Imágenes para compartir | `share-cards.tsx`, `taste-card.tsx` | Q, % y título | — |

Los ficheros sin ruta están en `frontend/components/`.

**Sin cuenta** se abren la portada, `/try/mlt`, `/try/group`, la ficha, las personas y el QuickLook de todas
ellas. No llevan motivo ni los botones de guardar, vista y «no me interesa»: en su sitio hay un
enlace para registrarse. `/why` sí pide cuenta, porque habla de la biblioteca del lector.

## 3. El QuickLook

Panel de 420 px a la derecha desde 1024 px, con la página utilizable; hoja desde abajo en el móvil. Quien lo
abre pasa lo que ya sabe (`QuickLookFilm`, con `look(film)` del shell) y el resto llega de
`GET /api/movies/{id}`. El contenido es el mismo se abra desde donde se abra:

1. Imagen de fondo, póster con Q, título, año · duración · dos géneros, dirección y tu nota si la has visto.
2. Las notas en una fila. Si no se ha estrenado, la frase del estreno en su lugar.
3. Plataformas y, si se va de una, cuándo.
4. Motivo, con «ver el desglose».
5. Sinopsis, tres nombres del reparto (cada uno lleva a su página) y tu reseña.
6. Abajo, siempre a la vista: guardar o quitar, «ya la he visto» y «no me interesa» (si no la has visto),
   ficha y Letterboxd.

**Qué motivo gana:** el de la pantalla de origen (`reason`: similares, grupo, Magic Box, mapa), luego el de
la fila del feed, luego `/why` y, si no hay nada, una frase general cierta para esa fila. Las pantallas
que no recomiendan (perfil, estadísticas, descartadas, vistas en la web) no pasan ninguno y no sale.

**Sin cuenta** no sale el desglose (`/why` pide sesión, `middleware.ts`) y el botón invita a registrarse.

## 4. Volver a comprobarlo

```bash
# quién usa cada pieza compartida
grep -rnE "<(MovieCard|QBadge|Ratings|Providers|FilmReason|QuickLook)\b" frontend/app frontend/components --include=*.tsx
grep -rnE "\blook\(" frontend/app frontend/components --include=*.tsx          # puertas del QuickLook
# datos escritos sin pasar por su función
grep -rnE "runtime\}|\}m\`|min\`" frontend/app frontend/components --include=*.tsx
grep -rnE "\.title\b" frontend/app frontend/components --include=*.tsx | grep -v localizedTitle
grep -rln "title_es" backend/routers   # si un endpoint no lo manda, la pantalla no puede traducirlo
```

La de los títulos da falsos positivos: donde la respuesta pasa por `useLocalFields`, `x.title` ya viene
traducido.
