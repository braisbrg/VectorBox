# Changelog

All notable changes to VectorBox. Format follows [Keep a Changelog](https://keepachangelog.com/1.1.0/);
versioning is [semver](https://semver.org/).

The entries below are written to be useful a year from now, so each one says **what was measured**,
not just what changed. Where a number appears, it was taken from the running system.

---

## [Unreleased]

**Upgrading:** run `alembic upgrade head` (one new column, the tagline in Spanish; the maintenance run fills it).

### Changed & Fixed
- **New app shell.** At 1280 px the feed's content is 1086 px wide (it was 830) and its first row starts at 331 px (it was 555).
  - The right-hand console is gone. Filters open in a drawer from a button in the feed, and from the bottom on a phone.
  - One film panel, Quick Look, replaces four. It says why the film is there and has watchlist, seen and not interested, always in reach. On desktop a poster opens it; it used to open Letterboxd in a new tab (Ctrl or ⌘ + click still does).
  - The top bar is one wide search field.
- **Films and the people who make them can be read without an account.** Their pages sent a visitor to the sign-in screen. They now open under a plain header, with the film's title and poster in the link preview; saving a film still asks for an account.
- **A film's page tells who made it, what it won and what you thought of it.**
  - Writers, music, photography, studio, countries and original title, with a link for each person; the eight names of the cast (three before); its Oscars and other main prizes; the rest of its series, in order; and the trailer.
  - A film is rated there, half stars included, and a mark made in VectorBox can be taken back. The page only said "seen": 63 of the 95 films marked in the app have no rating.
  - "Why this film" is no longer offered for a film you have already seen.
- **Whoever writes, scores or photographs a film has a page too**, and everyone's page leads to their other trades.
  - It says who they work with again and again, as links, and separates features, documentaries and shorts: Scorsese's "46 films" are 27, 13 and 6. The average Q is that of the features.
  - Films come by how many people have seen them on Letterboxd. TMDB's popularity opened De Niro's page with a 2026 release.
  - A page could carry the photo and the life of someone else with that name: Steve McQueen the director had those of the actor. The person is now the one whose films are in the catalogue.
- **"Why this film" cites a film only if it is really close.** It always named the three closest, however far: *Rear Window* for *Parasite*, no closer than unrelated films often are. It also compared only with the 400 best rated, and in the largest library the closest film was outside them for 44 % of recommendations.
- **The CSV for Letterboxd carries your rating**; it only had the title and the year.
- **Country names are Spanish in Spanish**, "Estados Unidos" and those that no longer exist included.
- **The landing answers on the spot.**
  - A title gives the films closest to it on the same page, with the other films of that name one press away ("Solaris" is five) and the director's page when the name is a director's. It used to send you to another screen to type it again.
  - A sentence shows how it was read: subject, country, years, length. It also says what could not be filtered by, and from which film on the years or the country were let go.
  - The posters come in the page itself. On a simulated mid-range phone the main content appears in 0.8 to 1.0 s; it took 2.3 to 2.8.
  - One line for whoever comes from Letterboxd, and a link to what Group does. `/try/magic` was a second copy of the landing and now leads to it.
- **Every film is shown the same way on every screen.** The inventory is in `docs/FILM_INFO_MAP.md`.
  - One card for the feed, watchlist, landing, director and "more like this" rows: Q (yellow from 90), year, length and a two-line title. On a mouse, save, seen and not interested sit in a bar at the foot of the poster.
  - Quick Look is a side panel on desktop and the page behind stays usable: picking another poster changes the film. It has the same contents from every screen, and every poster now opens it.
  - Outside ratings carry their base (`4.2/5`, `8.4/10`). A star is only ever your own rating.
  - Release and leaving notices are written out: "3 days on filmin", "opens 25 Dec". A date from another country names it; the label "WW" carried the US date.
- **Every feed row holds what its title says.** Measured on seven accounts before and after:
  - **Upcoming releases** read a mark that only the seed script sets: 61 films with a Spanish date ahead of them (the next Jumanji, Zelda, Starfighter) could never appear. The row now takes what opens in the reader's country within six months: first what is on their watchlist, then the most awaited and the closest to their favourites. Films with no date, or dated only in a third country, are gone.
  - **Hidden Gems** were 70 of 70 in a language other than English, because of a 15 % bonus for being foreign that outweighed quality and taste together. It is gone, and the 100,000-vote ceiling now binds on Letterboxd as well as on IMDb.
  - **Themes** are chosen by tone and subject, not by genre alone. "Based on True Crime" held two or three real cases in twenty and now holds twenty; "Subtitles Required" offered films in the reader's own language. "Another theme" goes to the next one; it skipped every other.
  - The row like your old favourites no longer fills with films rated by a dozen people, the actors' row leaves out documentaries, and "Popular on Letterboxd" stops at 20 films (it held up to 66).
  - Five rows say what they are: "In Your Watchlist, on Your Services", "Like Your Old Favorites", "Upcoming Releases for You", "With Your Favorite Actors" and "Popular on Letterboxd This Week". The help text of eight was rewritten.
- **The sidebar folds without moving anything.** The logo stands alone, the button lives at the foot and stays under the pointer, the icons keep their place, and the account menu is there when folded too.
- **The feed starts with what is yours.** Picked for you, your watchlist on your services, "Because you watched", releases and hidden gems come first, then the rest, "Popular on Letterboxd" included. Smaller posters let two rows fit a screen. A film of your watchlist about to leave a service keeps its notice in the watchlist row, and goes first.
- **"Because you watched" changes every day** among your five best films, one per saga. It started from the same film until the library changed.
- **Actors have a page**, like directors, and both are links in Quick Look and on the film's page.
- **The search bar says what it is**: Magic Box, by name, with a sentence to try that searches on click, and "Ctrl K" outside a Mac.
- **Magic Box puts first what fits the request.** Its order was the quality order whatever was asked (rank correlation 0.94 with the score, 0.08 with the match, over 22 searches). The match now weighs three times: 0.79 and 0.24, "road movie" opens with *Easy Rider*, and the labelled searches score the same (nDCG@10 0.876, it was 0.873).
  - It understands "short": "una peli corta", "nothing too long" or "short comedy" look between 40 and 90 minutes, and "short films" up to 40. "Short and weird, like Lanthimos", one of its own examples, opened with a 141-minute film and now and then found nothing.
  - "Short" counts wherever it is said. After an age or a subject it was ignored: "an old short quinqui film". When fewer than three films of the subject last under 90 minutes it reaches 105, because the quinqui classics last 95 to 105.
  - "Old" and "classic" date the film, not the things in it: "an old house", "classical music" and "a classic car" were limited to films before 1985.
  - A request made only of filters ("French cinema", "documentaries", "science fiction") picks the best of the catalogue. "Cine francés" was compared with the word "cinema" and brought documentaries about cinema. A film's country is the first it lists: *Terminator 2* also lists France.
  - "Anime" is Japanese animation: "sci-fi anime" brought *Star Trek* and *Dune*. English requests take the same short cuts as Spanish ones.
  - The examples change every day: six of 24, each one searched in Spanish and in English.
- **Magic Box reads the sentence itself and asks an AI model only for what it cannot.** Groq's free tier went from 1,000 to 100 requests a day in December 2026, for the whole site, and the model also made things up: countries, languages and awards nobody had written.
  - Rules and the catalogue's own data read, in both languages: genres, countries (the USSR and both Germanies too), people and what they did, studios, streaming services, years, length, awards, tone, "black and white", "directed by women", some 200 themes, "without…" and "like X but sadder". Of 131 phrases written by another model without seeing the rules, 5 needed the AI after the general faults were fixed; 40 on the first run.
  - It knows who won what: the Palme d'Or, the Golden Lion and Bear, the Golden Shell, the Goyas, Golden Globes, BAFTAs and Césars, the main Oscars and eight festivals, 4,193 films in all. "Palme d'Or winners" was told that it could not be done; "Oscar for Best Picture" took any Oscar, and "BAFTA winners" let in films that were only nominated.
  - It knows the catalogue's own subjects in Spanish: 5,351 of them, where some 200 had a name. Of 312 requests that another model wrote for subjects taken at random, 199 needed the AI and now 23 do, and the films with that subject among the first ten go from 0.7 to 2.8.
  - Without any AI, 209 of the 220 first films are right in Spanish and 211 in English, over 22 ideas searched in both. The same 24 phrases that the previous version got right 11 times are right 21 times.
  - What the model returns counts only if the sentence says it.
  - **It says what it used to keep quiet:** how many films are left out because you have seen them, with a button to show them, and what it has no way to filter by ("no cheap jump scares").
  - The labels under the box are in the reader's language and words, and can be removed one by one. A removed label also leaves the search: taking off "comedy" went on looking for comedies.
  - It answers instead of closing the door. It refused 8 of 12 good descriptions in Spanish and 4 of 12 in English; the bar is now what separates them from six sentences that are not about films.
  - "Like X" lists follow the same order as every other. In 50 of them, 4.06 of the first ten had a Q under 55; now none does.
  - The second AI call, for requests with three or more conditions, is gone. It cut the list to five films for people with an account; a guest saw twenty.
  - Results in Spain never said that a film was on Disney+ or Movistar Plus+, over a thousand films each: the names were spelt another way.
  - Short films only when asked for, as in the rest of the site.
- **A long biography can be read in full** on director and actor pages, with a link to Wikipedia in the reader's language. It was cut at four lines, with nothing to press.
- **The reason for a recommendation is a fact that can be checked.** It could name a film the reader had rated badly: 48 % and 52 % of the time in two accounts with few ratings. It now only names films they liked, and only says two films are alike when they are closer than unrelated ones get.
- **Closeness is always the same percentage.** Group sync showed the raw cosine and "fits everyone" without checking. On the shareable card, every pair measured read 93–96 %; now they range from 55 to 96 %, lower the more films each has rated.
- **Fixed along the way:**
  - The map and the "why this film" page name the same cluster for 93 to 100 % of films, depending on the account; it was 81 to 100 %.
  - Streaming services lost their order, and "not on any service" also appeared when that could not be found out.
  - Films with two directors name both. Spanish titles reach search suggestions, the director page, onboarding, dismissed films and the share cards.
  - A visitor without an account was sent to the sign-in screen by links to the "why" page; they are no longer offered.
- **Spanish titles are the ones used in Spain.** TMDB sends one translation per country and the last one won, usually Mexico's: "Sueño de fuga" is now "Cadena perpetua", "Duro de matar" is "Jungla de cristal". 4,684 titles changed, 1,330 more went back to the original, which is what Spain uses ("Pulp Fiction"), and 627 of the 1,369 films in Spanish no longer show their English title ("Pan's Labyrinth").
- **A Letterboxd sync brings everything you marked as watched.**
  - The public RSS stops at the ten latest films. The sync now also reads the diary and the list of films watched, back to what it already holds. On an account that had not synced since September it added 106 films, 27 ratings and 8 reviews; Letterboxd lists 462 and only its 3 series are left out.
  - The like has another name in the feed than the one the code read, so every sync wrote "not liked" over it. Reviews were never read at all.
- **Letterboxd is asked once for each thing.** Counted on a stand-in site, for a reader with 460 films and a watchlist of 660:
  - A first sync made 794 requests, one page per film although the catalogue held them all; it makes 33. On a real page the catalogue answered for 49 of 72 films, all of them right, and the rest are asked once.
  - A day with one film logged made 34, because logging takes the film off the watchlist and that read as a removal made by hand; it makes 4.
  - Every request of every reader now waits in one line, about one a second, and five refusals in a row stop it for fifteen minutes. Each sync kept its own pace, so ten people joining together were ten crawlers.
  - Group sync asked for each guest again with every filter change; it asks once an hour.
- **Taste groups for whoever joins with just a Letterboxd name.** Only a ZIP and the first ratings built them, so a library brought by sync had none: 0 on the map and the profile for 938 films that make 4. A sync and a rating now rebuild them when a tenth of the films enjoyed is newer than the groups.
- **A service failing for a moment leaves nothing behind.**
  - A feed asked for while Qdrant did not answer kept an empty taste signal for 24 hours; it keeps it one minute.
  - Without Redis the title search answered 500 and three signals of the feed were lost. Both work without it.
  - A restart in the middle of an import refused the next upload for up to 30 minutes and left the first bar still. It is freed at start, and the bar says what to do.
  - Two readers missing the same new film added it twice at once, and the second one failed.
- **The daily Letterboxd sync also runs after a night with the machine off**, ten minutes after it comes back.
- **A film can be taken off the watchlist** from its card, Quick Look and its own page; before, it could only be added again.
- **On a phone, touching the right edge of a poster dismissed the film or marked it as seen.** The hover buttons were invisible there but still took the tap, on 34 of the poster's 118 px.
- **The welcome guide no longer opens by itself** over the screen two seconds after arriving; its button is highlighted until it is opened once.
- **Browser tests rewritten** on Clerk's testing tools: a guest's ratings reach their account, filters survive opening a film, title search to watchlist, no sideways scroll at 375 px, and the sign-in form's language. The old suite drove a PIN form that no longer exists.
- **"Popular on Letterboxd" survives a feed cache bump.** The list was stored under the feed's cache version, so raising it to v4 hid the row until the next daily scrape.
- **Rating films quickly on the carousel** started one clustering per film, all at once: 14 collided in one run of 15 films. A burst now rebuilds the clusters once, after the last rating.
- **Maintenance and backup scripts:**
  - **Restoring a backup works.** `restore_manager.py` replayed the dump over the existing tables, every statement failed and it still reported success; it also deleted the live Qdrant collection before loading the new one. It now loads both copies aside, swaps them in only when they are whole, keeps the previous ones and exits 1 on failure. Tested against real Postgres and Qdrant servers, a broken dump included.
  - `backup_manager.py` deletes its snapshot from the Qdrant server after downloading it (five of them held 1 GB) and names the archive `.zip` only once it is complete.
  - **Release dates follow TMDB.** The refresh reused the dates stored when the film was added, so a postponed film kept its first one. Films without an IMDb id (518) are refreshed too.
  - Letterboxd averages are asked for again after 30 days when MDBList had none (1,682 films) or the film is recent.
  - The metadata refresh waits out a network cut. One of about 40 seconds had ended it at 658 of 21,903 films, and the run counted it as a success.
  - A failed maintenance phase makes the run exit 1; it used to end as a success. One user's failure no longer spoils the re-cluster of those after them.
  - Mood axes: an anchor title shared by several films means the best known one. "Solaris" was the 2002 remake.
  - Scheduled jobs missed while the machine was asleep run when it wakes, and the neighbour table that group sync reads is rebuilt if Redis loses it.
  - `setup -clean` asks before deleting the database.
  - The maintenance run writes its log again: an import had raised the log level and the whole run was silent. Restores unpack into a folder of their own; with leftovers in the shared one, the older dump was the one restored.
- **Accessibility and small text:**
  - Text of 7 to 9.5 px is now 10 px, and text of 10 px is now 11 px (271 places, plus the shared classes).
  - Dialogs, the accent picker, the error pages, four loading messages and the reason shown for a recommendation follow the chosen language; "Semantic Match" and six other labels were always in English.
  - The "why this film" page is translated; it mixed in sentences the API writes in English.
  - A taste cluster is no longer named with half a word ("Wh") when the model runs out of tokens.
  - A signal that counts in the "why this film" percentages no longer reads "inactive".
  - In Spanish, the sign-in and sign-up forms, release dates and "leaving soon" notices, genres, and the film titles on the profile, statistics, map and "why" pages are Spanish too.
  - On desktop, filter sliders were 5 px tall to grab and icon buttons 22 px; both are 24 now, and the sliders have the square thumb and a visible track.
  - Guest feed and onboarding have the headings and main region a screen reader navigates by, and Clerk's sign-in buttons show keyboard focus.
- **`/robots.txt` and `/sitemap.xml` can be read by search engines.** Both answered with a redirect to `/login`.

## [3.3.0] — 2026-12-22

**Upgrading:** back up first, run `alembic upgrade head` (seven new migrations) and rebuild both
images, since the lockfiles changed. `.env.example` lists the new optional settings.

**Removed endpoints:** `GET /api/recommendations/clusters/{user_id}` and `GET /api/users/{username}/activity`, which the
web app no longer called.

### Security
- **Patched `semver` (`GHSA-rfgr-cjwv-66j6`) & dependency cleanup (`feature/block-0-deps-security`):**
  - Added `semver: '>=7.8.6'` override in `frontend/pnpm-workspace.yaml` and updated frontend dependencies from Dependabot PR `#141` (`@clerk/nextjs 7.15.3`, `@tanstack/react-query 5.108.4`, `axios 1.22.0`, `framer-motion 14.14.0`, `lucide-react 1.84.0`, `tailwind-merge 3.7.1`, `tailwindcss`/`@tailwindcss/postcss 4.3.5`, `postcss ^8.5.34`, `@playwright/test 1.66.1`, `@types/node 26.6.11`, `@types/react 19.3.3`), removing the redundant direct `@clerk/shared` pin (single deduplicated `@clerk/shared@4.55.0` in lockfile). Verified `pnpm -C frontend audit --audit-level=low` reports **0 vulnerabilities**, `tsc --noEmit` exits `0`, and `pnpm -C frontend build` completes `25/25`.
  - Updated 20 backend dependencies from Dependabot PR `#143` (`fastapi 0.168.0`, `uvicorn 0.56.0`, `httpx 0.29.0`, `sqlalchemy 2.1.10`, `psycopg 3.3.10`, `pydantic 2.14.4`, `pytest-asyncio 1.5.0`, `tqdm 4.70.1`, `pip-audit 2.10.1`, `feedparser 6.0.14`, `beautifulsoup4 4.15.0`, `apscheduler 3.11.3`, `curl_cffi 0.17.1`, and OpenTelemetry `1.46.1` / `0.67b1`) and recompiled hash-pinned `backend/requirements.lock` (`142` packages, `torch==2.15.0+cpu`, zero CUDA packages).
  - Kept `qdrant-client==1.19.0` locked with `qdrant/qdrant:v1.18.0` and held `scikit-learn==1.9.1` (`1.10.0` requires Python `>=3.12`); added Dependabot ignores for `python >=3.12` (Docker `/backend`) and `qdrant-client` (pip `/backend`) in `.github/dependabot.yml`.
  - Verified `opentelemetry-instrumentation-sqlalchemy==0.67b1` now supports `sqlalchemy >= 1.4.3, < 2.2.0` (restoring SQLAlchemy 2.1 instrumentation compatibility). Rebuilt `letterboxrecommender-backend` and verified `pytest -q` (**`768 passed, 46 deselected`**) and `scripts/security_audit.py` (**0 vulnerabilities**).

### Changed & Fixed
- **Security and user-flow pass:**
  - **Oversized requests are cut while they arrive** (`413` past 1 MB, 11 MB for the ZIP). The API used to read the whole body before checking the session: 60 MB sent with no account took `7.0 s` on `/api/search/try` and ended up in the log. The log no longer records what a rejected request contained.
  - Ids too large for the database and null characters answer `422` instead of `500`.
  - **Guest carousel:** when loading more films failed, the page asked again without pause (41 requests in seconds). It now asks once and offers a retry. A rating that could not be saved says so and no longer counts towards the 15.
  - Rating a film from the carousel clears an earlier "not interested", and undoing that rating keeps the film on the watchlist if it was there.
  - Signing out also forgets the recent Magic Box searches kept in the browser.
  - **Verification:** `pytest -q` `781 passed` (4 new), `pnpm audit` and `security_audit.py` `0` vulnerabilities, 36 private endpoints refused without a session, and the guest and ZIP import flows run end to end.
- **Full review sweep, performance first (`fix/full-review-sweep`):**
  - **Speed**, on a 398-film library, before and after (cold caches): feed `1308 → 840 ms`, filtered feed `1588 → 864 ms`, taste map `915 → 310 ms`, "why this film" `239 → 151 ms`. The rows that were compared came out the same, apart from the random ones and the fix below. What it was: full film rows read where a few columns were enough, Qdrant payloads nobody used (`161 ms` against `15.6 ms` for 500 points), and searches run one after another.
  - **Redis was full** (`255.8` of `256 MB`), 7,027 cached TMDB films of about 33 KB each. They now keep only the fields that are read, and bulk refreshes no longer fill the cache.
  - **Nine duplicate indexes dropped** (`55 MB`, migration `f0a1b2c3d4e5`).
  - **"Available on your services" only looked at the 200 best films of the watchlist.** It reads all of it: with one platform selected, a test account went from 5 films to 12.
  - **Filters:** opening a film and closing it put the sliders back to "any" while the feed stayed filtered. They keep their value, in the rail and in the mobile sheet; a failed search shows an error with a retry, and a slow answer no longer overwrites a newer one.
  - **Privacy:** 77 films carried a link to a member's own Letterboxd page, copied from their RSS feed. The migration rewrites them, and 887 `boxd.it` short links, to the public film page; the sync no longer stores them.
  - **Magic Box, reroll, watchlist and save buttons** say when something fails instead of staying silent, the Magic Box opens with the cursor in its field, and its suggestions are translated. The page declares its real language when it changes.
  - The TMDB circuit breaker opened after scattered errors over days; it now counts consecutive ones only.
  - **Verification:** `pytest -q` `777 passed` (5 new), `tsc` `0`, `pnpm build` `25/25`, and a browser pass at `1280` and `375 px`.
- **Skip Clerk `dev-browser-missing` handshake on cookieless & stale-cookie dev requests (`fix/skip-clerk-dev-handshake-cookieless`, `fix/catch-clerk-dev-handshake-redirect`):**
  - Updated `frontend/middleware.ts` to bypass `clerkMiddleware` when a request has no Clerk session/dev cookies (`__session`, `__clerk_db_jwt`, non-zero `__client_uat`) or `__clerk*` callback params, and to intercept dev-only `*.clerk.accounts.dev/v1/client/handshake` redirects triggered by stale `__client_uat` cookies (still enforcing `NEXT_LOCALE` negotiation and redirecting protected routes without session cookies directly to `/login`). Eliminates the 307 redirect that blocked embedded browsers from loading `http://localhost:3000/`.
  - Verified `tsc --noEmit` (`0`) and `pnpm -C frontend build` (`25/25` in `520ms`).
- **UI Phase 1 — 5-pillar navigation, `/you` hub, `/set` consolidation & `SEC-GROUP` `F14` opt-out (`feature/ui-phase-1-ia-settings`):**
  - **Navigation & `/you` hub:** streamlined desktop sidebar to 5 pillars (`Feed · Similares · Grupos · Watchlist · Tú`, keeping Magic Box accessible everywhere via topbar / `⌘K` and keeping `/mb` reachable as fallback); added shared `YouHubTabs` (`Overview · Map · Stats`) across `/you`, `/space`, and `/stats`, kept mobile bottom-tab bar visible inside the hub with `Tú` highlighted (`isYouHubRoute`), updated `AppTooltip`, and removed duplicate map/stats buttons from `/you`.
  - **Settings consolidation & `UploadZone` retirement:** condensed `/set` from `7` to **`4` tabs** (`account & privacy`, `library & import`, `discovery & streaming`, `appearance & about`) backed by one shared `["user-prefs"]` query/mutation; added `min_vbs` quality floor control (`Auto [45–62]` vs `Manual Q0–Q85` slider), `rss_auto_sync` daily sync toggle, and `F14` `group_discoverable` opt-out toggle; retired `frontend/components/upload-zone.tsx` (replaced by `ImportWizard` in `/set` and CTA links in `FeedContainer`); translated all hardcoded copy in `import-wizard.tsx`, `import/page.tsx`, and `settings-view.tsx` (`en.json`/`es.json` parity **`755/755`**, `0` missing static keys).
  - **Backend `F14` (`users.group_discoverable`, default `true`):** added Alembic migration `e9f0a1b2c3d4` (`d8e9f0a1b2c3 → e9f0a1b2c3d4`), schema/API support in `PATCH /api/users/me/preferences`, and opt-out enforcement in `RSSService` + `POST /api/rss/group/vibe` (opted-out users remain usable when requesting themselves). Added 4 hermetic tests in `backend/tests/test_group_discoverable.py`.
  - **Verification:** `tsc --noEmit` (`0`), `pnpm -C frontend build` (**`25/25`** in `413ms`), i18n parity (**`755/755`**), `alembic upgrade head` (`d8e9f0a1b2c3 → e9f0a1b2c3d4`), `pytest -q` (**`772 passed, 46 deselected`**). Live `375 px` browser pass pending port `8000` availability.
- **Final backend audit, hardening, perf optimization & >=25% LOC pruning (`feature/backend-final-audit-pruning`):**
  - **Codebase pruning & deduplication (`90` backend files, excluding `alembic/` & `tests/`):** reduced total backend LOC from `raw=29,440` / `non_blank=25,796` (`prod=20,059`, `scripts=5,737`) to **`raw=22,029` (`-25.17%`)** / **`non_blank=19,327` (`-25.08%`)** (`prod=15,867`, `scripts=3,460`) via consolidated helpers, script/enricher deduplication, `QdrantService._dense_of` reuse, shared `acquire_lock`/`release_lock`, `_demote_by_anti_vector`, and `_watchlist_where`.
  - **Security & reliability hardening (2 audit rounds):** enforced `ingest_budget` (40/hr) on `GET /similar/{tmdb_id}` and `POST /rss/group/vibe` (with atomic check-and-increment Lua `_INCR_EXPIRE_LUA` in `cache_service.py` so denied batches never burn remaining quota); eliminated unconditional `r.delete()` on `rss:syncing` and guarded `_LOCAL_SYNC_LOCKS` before Redis lock acquisition (`routers/rss.py`); redacted `REDIS_URL` credentials (IPv6 & optional-port safe) and reused `get_qdrant_service()` in `main.py`; closed `_qdrant_service` in `close_services()` and released read transactions at auth boundaries (`dependencies.py`) and before `curl_cffi` scraping (`routers/users.py`); added `consume_ingest_budget`/CSV row caps/country allowlist tests (`test_final_audit_hardening.py`).
  - **Performance & correctness fixes (verified clean in Round-2 re-audits):** enforced full `movie_quality_gate()` predicates on preloaded `movies_by_id` in `hybrid_reranking`; restored `cleared_filters` forwarding in `natural_language_search`; fixed zero-norm candidate misalignment in `_compute_auteur_signal_raw`; popped `fallback_vbs` unconditionally in `_format_movie_result`; returned `None` on `curl_cffi` `ImportError` in `ScraperService`; cleared stale `affinity_scores` when `hidden_gems` widens from a starved pool; bounded `_enrich_movie_background` (singleton TMDB + `close()` + max 5 unique tasks), ZIP `process_single_movie` (`Semaphore(6)`), and BYW anchor retries (`[:10]`); added `UNSET` sentinel for `anti_vector`/`user_center_vector`, `load_only(...)` projections on hot queries, Redis-cached `TMDBClient.search_movies_raw`, `desc(Movie.popularity).nullslast()`, `provider_service` on `get_random_row`, and `qdrant.aclose()` / early return in `maintenance_orchestrator.py` and `enrich_vectors.py`.
  - **Verification:** `pytest -q` (**`768 passed, 0 failed, 46 deselected`**), `pnpm -C frontend exec tsc --noEmit` (`0`), `pnpm -C frontend build` (`25/25`, exit `0`).
- **Full product-audit fixes across backend, contracts, legal docs & Mood Option A (`feature/product-audit-fixes`):**
  - **Upload, onboarding, auth & GDPR:** guarded `llm_client.close()` when only `GEMINI_API_KEY` is configured (`upload_pipeline.py`); moved `letterboxd_username` check before ZIP parsing, deferred `ZipUpload` insert until background success, moved `maybe_complete_onboarding` inside the live `AsyncSessionLocal()` block, and replaced `update_progress(-1)` with `task_store.fail_task` (`upload.py`); removed 4 no-op tags from `TAG_FILTERS` and `tag-selector.tsx`, wired `runtime_at_most` + `exclude_keywords`, dropped `"Drama"` from `Temáticas oscuras`, and invalidated cache after post-rate clustering (`onboarding.py`); resolved semantic flag conflicts in `move_guest_rows` and switched post-claim clustering to `real_onboarding_rating_clause()` (`auth.py`); fixed `datetime.utcnow()` in `cleanup_anonymous_users.py`.
  - **Persistent user preferences, Letterboxd unlink, GDPR deletion & scheduler:** added `users.rss_auto_sync` (`d8e9f0a1b2c3_add_rss_auto_sync.py`); persisted `country_code`, `streaming_providers`, and `rss_auto_sync` via `PATCH /api/users/me/preferences`; added `DELETE /api/users/me/letterboxd` and self-service GDPR `DELETE /api/users/me`; preserved non-rating flags on `DELETE /api/users/me/ratings/{tmdb_id}`; added `.nullslast()` on `defining_films` and included unrated likes in `/me/profile` + `liked_films`/`vs_crowd_letterboxd` in `/me/stats`; prevented `phase_popular_refresh` from closing FastAPI's live shared Redis client (`close_redis=False`), added `TRUSTED_HOSTS`-safe loopback `Host` header in `warm_showcase_if_cold`, and added daily `04:00 UTC` `run_rss_auto_sync` for up to 15 active linked accounts.
  - **Feed, Mood Option A, Watchlist, Actions & Directors:** removed `random_picks` (12 rows), separated `DEDUP_ORDER` (`picked_for_you` before `popular_letterboxd`) from `DISPLAY_ORDER`, moved `FILTERED_ROW_CAPS` after dedup, excluded `|flt:` keys from `get_cached_rank`/`get_cached_feed_tmdb_ids`, propagated `include_shorts` to `leaving_soon` and BYW fallbacks, widened `wildcard` pool (`1500`, `VBS >= 60`), fixed `upcoming` `is_adult`/`is_excluded` + dynamic `country`, added `force_refresh` on `GET /feed`, fixed `auteur`/`cult_actor` `full_metadata=True`, removed `.limit(500)` before provider filtering in `GET /watchlist`, aligned `/hidden-gems` reroll to `SIGNAL_C_MAX_VOTES`, cleared `is_rejected` on positive actions and `is_watchlist` on reject, invalidated cache on `POST /movies/{id}/rate`, surfaced `source="app"` in `watched-on-web`, added stale-`is_upcoming` date guard + `film_states` in `/directors`, and removed `MoodChips` from the feed rail (updated `mood_axes.py` to remove duplicate `"Mulholland Drive"` and add `"estilizado"` to `humanidad-`).
  - **Group Vibe & More Like This:** dropped dead `"cent"` from `LIST_WEIGHTS`, wired `focus` via `member_weights`, fixed `contributors` vector alignment via `_fetch_vectors_map`, moved likes scraping to background tasks, parallelized guest RSS fetching, added member `status` + `country_code` + empty `{"members", "recommendations": []}` shape + `MovieService.close()`, prevented concurrent RSS syncs; hardened `/similar` & `/similar/multi` (zero-norm guards, blocked anonymous synchronous ingestion, excluded `current_user` watched/rejected IDs, gated TMDB fallback, exposed `blend_mode`, gated before `cand_vecs`, hydrated `streaming_providers`).
  - **Real Trident v4 + VBS v3-B explainability & frontend contract alignment:** moved `GEM_IMDB_VOTES`/`GEM_TMDB_VOTES` to `utils/scoring.py`; rebuilt `explain_service.py` with real `vibe`/`auteur`/`crowd` signals (Redis `signal_cache` best-effort), all co-directors, unrated likes, `anti_vector_warning`, VBS v3-B `quality_breakdown` (`40/25/20/15` + `min_vbs`), centred cluster assignment, and `library_total`; removed fake `+{r.v * q} pts` and client presets in `/why/[id]`; fixed `useTaskProgress` `onError`, logout `localStorage` keys, `watchlist-search.ts` unknown runtime, `import-wizard.tsx` 409/RSS status/`rss_auto_sync`, `more-like-this.tsx` nullable score/error/`blend_mode`, `movie/[id]` dynamic `country` + cache invalidation, `explore` `<Suspense>`, `land.chip_heist`, `try.grp_note`, `privacy`/`terms` (Gemini/Groq/Clerk/TMDB/OMDb/MDBList, `SameSite=Strict`, 90d anon retention, self-service deletion); `en.json`/`es.json` parity **`710/710`**.
  - **Verification:** `tsc --noEmit` (`0`), `pnpm -C frontend build` (`25/25`, exit `0`), Python AST (`57` backend + `96` test files). `pytest` and Alembic upgrade deferred until Docker Desktop daemon is running.
- **Round-2 Helium re-audit fixes (`feature/product-audit-fixes`):**
  - **Critical blockers & backend correctness:** imported missing `Field` and `StrictInt` in `backend/models/schemas.py` (`UserResponse.streaming_providers` `NameError` and rejecting boolean coercion in `UserPreferencesRequest.streaming_providers`); fixed `_read_cached_trident_signals` in `explain_service.py` to match Redis `signal_cache` list-of-dicts payloads (`[{"movie_id": ..., "score": 1.0}]`) and added a bounded fallback disliked-films query when libraries exceed 400 rows; stopped `get_main_feed` from caching post-dedup section mutations (so 24h `popular_letterboxd` is never cached missing items removed by shorter-TTL rows), normalized `_section_key` country casing, removed the early inner `return None` in `get_cached_rank`, sorted `include_tmdb_ids`, forwarded `include_tmdb_ids`/`mood_*` to `hidden_gems` Qdrant search, and returned `[]` on empty `include_tmdb_ids=[]` (`qdrant_service.py`, `recommendation_engine.py`); fixed `get_upcoming_section` non-ES/US local dates to read `release_dates[cc]`; propagated `include_shorts` through `get_signal_b_auteur`; added 6h-throttled `User.last_active_at` touch in `get_current_user` so `run_rss_auto_sync` stays active for Clerk users; skipped wildcard `TRUSTED_HOSTS` in `_showcase_host_header`, moved auto-sync delay before lock acquisition, and made Redis lock failure fail closed (`scheduler.py`).
  - **Routers, services & auth:** guarded `/similar/{tmdb_id}` background ingest to authenticated users, fixed TMDB fallback gate bypass (checking existing DB rows without gate before filtering/skipping), switched to cached `tmdb.get_movie_recommendations`, passed `exclude_tmdb_ids` to Qdrant, guarded `release_date` parsing and `v is not None` in `/similar/multi`; added `RSSService.aclose()`, converted `_warm_likes_centroid_bg` to a `@staticmethod` bounded by `asyncio.Semaphore(2)` (no request DB retention), deduplicated `GroupVibeRequest.usernames` + validated `country_code` regex, and added UUID Lua-checked locks for `rss:syncing:{uid}` (`rss_service.py`, `rss.py`); skipped transient `Exception` results in `ProviderService._fetch_and_upsert_ids`, chunked bulk upserts (`500`), deduplicated `get_providers_batch`, applied `es_ruido`/uppercase/`commit()` in `save_providers`, and preserved `quota_used` when headers omit it (`streaming_availability_client.py`); fixed `mark_watched` conflict so already-watched Letterboxd rows stay `source="letterboxd"`, tagged new `reject_movie` rows as `watch_count=0, source="app"`, and checked `isascii()` in `_parse_provider_ids`; added `upload:processing:{uid}` Redis lock, `rollback()` after `maybe_complete_onboarding` error, `get_user_or_404`, and guarded embedding/Qdrant init errors inside `try` (`upload.py`); wrapped nullable booleans with `COALESCE` and included `merged_liked` in `move_guest_rows` (`auth.py`); cleared `ZipUpload` in `DELETE /me/letterboxd`, cleared `groupsync:likes_*` keys in `DELETE /me`, synced `StreamingProvider.country_code` on country updates, closed `ScraperService` in `link_letterboxd`, updated `trident_legs` docstring (`users.py`); bumped `RateMovieRequest.rating` to `ge=0.5` (`movies.py`); excluded rejected films from `best_unseen` (`directors.py`).
  - **Frontend contracts, i18n & privacy:** added missing `why.crowd_1` (plus `why.no_signals`, `setb.unlink_lbxd*`, `setb.rss_already_running`, `wiz.taste_onboarding_note`, `aria.reroll_gems`), removed 10 orphaned keys (`en.json`/`es.json` parity **`708/708`**, `0` missing static `t()` keys); guarded `dominantReason` zero-signal degradation and stopped conflating `gem.note` with `crowd`; rendered dynamic VBS weights from API in `/why/[id]`; guarded `similarity_score != null` in `/movie/[id]`; moved `updatePreferences` out of React state updaters and caught `handleFilterSearch` errors (`app-shell.tsx`); wired `unlinkLetterboxd()` with confirmation, handled `already_running` RSS responses, and decoupled `deleteAccount()` from `handleLogout()` errors (`settings-view.tsx`); fixed `ImportWizard` RSS polling (`stepRef`, `"enrich"` transition, honest onboarding tag copy) and cleaned `tag-selector.tsx` comments; removed dead `random_picks` branches, prevented `handleForceRefresh` race via `cancelQueries`, fixed `hidden_gems` reroll label, reset `blendMode`, localized `GroupVibePicker` QuickLook + hid guest tip on unavailable members + reset `providerFilter` on country change, passed `countryCode` to `PairCardModal`, guarded `useTaskProgress` timeout/in-flight overlap; fixed `privacy/page.tsx` (`vb_anon_session` 30d cookie vs 90d DB cleanup, accurate Groq/Gemini payloads, Clerk deletion clarification) and `setb.delete_note`.
  - **Verification:** `tsc --noEmit` (`0`), `pnpm -C frontend build` (`25/25`, exit `0`, `5.3s`), i18n parity **`708/708`** (`0` missing static keys), Python AST (`647` files, `0` errors). `pytest -q` and `alembic upgrade head` still pending Docker Desktop daemon startup.
- **Magic Box precision pass: structural parity in `catalogue_selection` & `item_to_item_search`, kids animation, Italian country fallback & Tier-2/auth verification (`feature/magic-box-precision`):**
  - Enforced every active structural constraint inside `backend/services/search_pipeline.py::catalogue_selection` (`max_runtime_minutes` via `runtime_at_most`, `min_runtime_minutes`, `year_min`/`year_max`, `min_oscar_wins`, `min_imdb_rating`, `min_metacritic`, `min_rating`, `countries`, `original_language`, `spoken_languages`, and `require_all_genres` when `audience_request` has multiple genres) wired cleanly via `_catalogue_kwargs_from_intent` in `backend/routers/search.py`; `ensure_audience_request` preserves both `"Family"` and `"Animation"` when animation is requested. Eliminates false positives measured in earlier sweeps (*Project Hail Mary* on `"pelis con Oscar a la mejor película"` -> `0` non-Oscar leaks across `12` results; *The Sound of Music* 174m on `"family friendly animation under 100 min"` -> `0` live-action/overlong leaks across `12` results).
  - Hardened `backend/services/search_pipeline.py::item_to_item_search`: added batch PostgreSQL hydration (populating `vectorbox_score`, `title_es`, `overview_es`, `imdb_rating`, `metacritic_rating`), gated out `<10`-vote stubs (`vote_count >= 10`, `is_excluded=False`, `is_upcoming=False`, `year IS NOT NULL`), applied active Qdrant/post filters when referencing a film with modifiers, and added `"but shorter"` runtime ceiling (`reference_runtime - 5`, verified on `"something like In the Mood for Love but shorter"`: `0` `>94m` leaks, `0` null VBS).
  - Added conservative `ensure_country_filter` in `backend/services/nlp_search.py` (fills `countries` from explicit country/nationality words only when `countries`, `original_language`, and `spoken_languages` are all `None` -> `"giallo italiano de los 70"` returns pure 1970s Italian gialli led by *Deep Red* and *The Bird with the Crystal Plumage*).
  - Verified live authenticated exclusion (`0/348` watched films leaked for `braisbg`), `watchlist=True` scoping (`20` watchlist-only films, `0` leaks), Tier-2 Deep Analysis (`search_with_reasoning` on `openai/gpt-oss-120b` native `json_schema`: `5/5` valid `ai_reason` items), `tsc --noEmit` (`0`), `pytest -q` without Redis (**`735 passed, 46 deselected`** including new tests in `backend/tests/test_magic_box_sweep.py`), `pytest tests/test_search_quality_panel.py -m integration -q` (**`23 passed`**), and `eval_search.py --json` (**`nDCG@10 = 0.8681`**, **`Recall@20 = 0.6102`**, **`Irrel@10 = 1.0833`**, **`MRR@5 = 1.0000`**).
- **Magic Box sweep: chip-removal 422 fix, title/director collision resolution, E102 & parser guards (`feature/magic-box-sweep`):**
  - Fixed HTTP `422` when removing parsed filter chips in `frontend/components/magic-box.tsx` (`PublicSearchRequest` `extra="forbid"` rejected `forced_intent`): replaced client `forced_intent` mutation with allowlisted `cleared_filters` (`CLEARABLE_INTENT_FILTERS` in `backend/routers/search.py`, keeping `forced_intent`, `safe_mode`, `quality_gate_bypass`, `open_request`, and `audience_request` locked), typed `SearchIntent` in `frontend/components/magic-box-results.tsx` (dropped open index), and rendered removable chips for `STUDIO`, `CREW`, `COUNTRY`, `Q`, `RATING`, `IMDB`, `META`, `OSCARS`, `MPAA`, `AWARDS`, and `AUDIO`.
  - Fixed title-collision hijacking (`Western` 2017, `Thriller` 2018, `Fear/Miedo` 1996, `Kurosawa` doc 2000, `Hitchcock` 2012 biopic): moved `try_parse_simple_intent` and prefixed `_try_director_fast_path` (`_DIRECTOR_PREFIX_RE`, e.g. `"películas de Denis Villeneuve"` in `179.8 ms`) ahead of exact-title lookup while preserving bare iconic titles (`"Fantasia"`, `"Ed Wood"`), filtered `is_excluded`/`is_upcoming` in `_lookup`, and added `_dominant_director_name` (resolving `"Akira Kurosawa"` across top-8 VBS even when `"Kiyoshi Kurosawa"` shares surname in tail) + `_resolve_single_director_best_film` in `_pick_reference_movie(..., substring=True)`.
  - Fixed post-Gemini E102 regression (`test_impossible_era_still_answers_the_subject`, which filled `21` 1950s hits with `top1=0.4706, conf=0.4382 > 0.430`): added `RELAX_TOP_COSINE_FLOOR = 0.49` (`needs_era_or_country_relaxation` in `backend/services/magic_search_ranking.py`) and top-10 filler cap in `relax_and_trim_results` when relaxation improves cosine by `>= +0.04`; excluded `Documentary` and kept `vectorbox_score DESC` order in pure studio `_catalogue_selection`, and replaced deprecated `.directors.any()` in `/autocomplete`.
  - Added deterministic post-parse guards in `backend/services/nlp_search.py::finalize_intent`: `ensure_decade_filter` (`de los 70 -> 1970..1979`, `de los 50 -> 1950..1959`), `guard_oscar_awards` (`Academy Award for Best Picture -> min_oscar_wins=1`), `guard_popularity_and_open` (prevents hallucinated `hidden_gem` and fixes inverted `open_request` between `"no sé qué ver, sorpréndeme"` and off-domain `"receta de tortilla de patatas"`), and `_empty_list_to_none`.
  - Verified across a 36-query live sweep + `cleared_filters` + `/autocomplete` (`warm_showcase.py` `6/6`, `heist70/es: 20`, `heist70/en: 16`), `tsc --noEmit` (`0`), `pnpm build` (`25/25`), `pytest -q` without Redis (**`732 passed, 46 deselected`** including `test_magic_box_sweep.py`), `pytest tests/test_search_quality_panel.py -m integration -q` (**`23 passed`**), and `eval_search.py --json` (**`nDCG@10 = 0.8681`** vs `0.8362`, **`Recall@20 = 0.6102`**, **`Irrel@10 = 1.0833`**, **`MRR@5 = 1.0000`** up from `0.9000`).
- **Magic Box v2: native JSON schema (`-instructor`), studios, crew fast-paths & kids safety (`feature/magic-box-v2`):**
  - Replaced `instructor` in `backend/services/nlp_search.py` with native OpenAI v2 `response_format` `json_schema` (`strict=False`), eliminated the `"gemini-2.5-flash"` hardcode in favor of `GEMINI_ENRICH_MODEL`, bumped `PARSE_CACHE_VERSION = "v2"`, and preserved both `max_retries=0` LLM clients + deterministic fallbacks; removed `instructor==1.17.0` from `backend/requirements.txt` / `requirements.lock` (`145 -> 142` locked packages).
  - Added TMDB studio canonicalization & Qdrant/PostgreSQL filtering (`production_companies` on `MovieSearchIntent`, `try_parse_simple_intent`, `search_pipeline._INTENT_FILTER_MAP`, `catalogue_selection`, and `movie_passes_post_filter`), direct studio-only catalogue fast-path (`"películas de Studio Ghibli"`: `12` hits in `76.6 ms`), and entity cliff bypass in `relax_and_trim_results` so combined studio+genre queries (`"terror de A24"`) return `16` hits (*Bring Her Back*, *Pearl*, *Backrooms*, *Heretic*, *X*) instead of slicing at the 85% cosine cliff.
  - Added creative-crew fast-paths (`composer`, `writer`, `cinematographer` in `routers/search._try_crew_fast_path`) and Qdrant ID-narrowed crew resolution (`_resolve_crew_tmdb_ids` with `vec_threshold=0.0`): `"música de Hans Zimmer"` (`456.4 ms`, `12` hits), `"guion de Charlie Kaufman"` (`300.8 ms`, `8` hits), `"fotografía de Roger Deakins"` (`344.3 ms`, `12` hits).
  - Tightened kids/family safety (`AUDIENCE_CUE_GENRES = ["Family"]`, `mpaa_ratings = ["G", "PG"]`, `exclude_genres=["Horror"]`, `*movie_quality_gate()` + watched/watchlist exclusions in `catalogue_selection`), enforced adult/upcoming/watched filtering in `item_to_item_search`, and added local genre/studio/era/country extraction (`extract_local_fallback_fields`) when Groq is unavailable.
  - Added `backend/tests/test_block_e_magic_box_v2.py` (8 hermetic tests) and verified `scripts/security_audit.py` (`0` vulnerabilities, `0` ignored), `pytest -q` (`722 passed, 46 deselected` with `REDIS_URL=redis://127.0.0.1:6399`), `tsc --noEmit` (`0`), and live `eval_search.py --json` parity (`nDCG@10 = 0.8362`, `Recall@20 = 0.6102`, `Irrel@10 = 1.25`, `MRR@5 = 0.9000`).
- **Backend hygiene, dependency pruning (`pandas` / `requests`) & CI Redis fix (`feature/block-d-backend-hygiene`):**
  - Replaced `pandas` in `backend/services/data_processor.py` (`DataProcessor`) with stdlib `csv` + UTF-8 BOM handling (`_read_csv_rows`, `_is_missing`), preserving every ZIP validation/rank invariant across all 6 Letterboxd CSVs; removed `pandas`, `python-dateutil`, `pytz`, and `tzdata` from `backend/requirements.txt` / `requirements.lock` (`149 -> 145` locked packages).
  - Replaced direct `requests` calls in `backend/scripts/backup_manager.py` and `backend/scripts/restore_manager.py` with `httpx` and swapped `backend/Dockerfile` `HEALTHCHECK` to stdlib `urllib.request` (retaining `requests>=2.34.2` only as a transitive security floor for `pip-audit`/`cachecontrol`/`instructor`).
  - Wired `sync_refreshed_qdrant_payloads` into `backend/scripts/refresh_metadata.py`, skipped unnecessary TMDB fuzzy searches in `backend/routers/rss.py` (`_resolve_watchlist_tmdb_id`) when scraped titles are missing, stamped `last_enriched` in `backend/services/movie_service.py` on valid TMDB details lacking `imdb_id` without forcing vector re-encoding, and disabled `@limiter.limit` in `test_preferences_min_vbs_validation_set_and_reset` so pytest runs without Redis in CI.
  - Rebuilt `backend` image (`uv pip install --require-hashes`), added `backend/tests/test_block_d_backend_hygiene.py`, and verified `scripts/security_audit.py` (`0` vulnerabilities, `0` ignored), `pytest -q` without Redis (`714 passed, 46 deselected`), and `tsc --noEmit` (`0`).
- **Trident v4: adaptive `min_vbs`, guarded `watch_count` + `source` provenance & *"From Your Vault"* (`remember`) (`feature/trident-v4-complete`):**
  - Added `User.min_vbs` (`NULL` = auto `min(62, max(45, round(median(loved_vbs))))` when `>=5` loved films else `62`; explicit `0..85` override in `PATCH /api/users/me/preferences` with `null` reset) and `UserRating.source` (`'letterboxd' | 'app'`, migration `c7d8e9f0a1b2` backfilling `source='app'` on `watch_count=0`). In live simulation, all 5 real profiles (`bbgkepler` `86.9`, `braisbg` `87.8`, `sabela` `78.6`, `guest_08ea65bf` `88.2`, `guest_b6f5bd18` `97.3`) retain `62`, while synthetic commercial/camp profiles adapt to `54` (`mean_cos 0.8199 -> 0.8239` and `0.8371 -> 0.8448`).
  - Replaced the unguarded rewatch booster with `guarded_rewatch_bonus` (requires `watch_count >= 2` AND `(rating >= 4.0 OR is_liked)`, bounded caps keeping `5.0★ > 4.5★+❤️ > 4.0★×N`) across clustering (`_score_rated_rows`, `_compute_kmeans_weights`), BYW anchor scoring, Signal B (`_compute_person_scores` before `collection_id` attenuation), and Signal C seed ranking: blocks `65/186` low-rated rewatches in `bbgkepler` and `6/10` unrated/unliked rewatches in `sabela`.
  - Updated `import_reconcile.untouched_rows` and all rating upserts (`movies.py`, `onboarding.py`, `recommendations.py`, `upload_pipeline.py`, `rss_service.py`) to track `source` cleanly alongside `watch_count != 0`.
  - Added the `"remember"` feed row (*From Your Vault* / *De tu archivo*, TTL `24h`, weekly deterministic rotation over `>=3` historical favorites watched `>365` days ago using naive UTC `watched_date` without recency decay, hidden below 3 anchors); added `backend/tests/test_block_c_trident_v4.py` and verified `pytest -q` (`709 passed, 46 deselected`), `tsc --noEmit` (`0`), and `pnpm build` (`25/25`).
- **Magic Box `include_genres` normalization & Compose env hygiene (`fix/post-e145-hygiene-and-genre-norm`):**
  - Added canonical TMDB Title-Case genre normalization (`normalize_genres` + `@field_validator("include_genres")`) in `backend/services/nlp_search.py` to coerce lowercase/alias strings (`"crime"`, `"sci-fi"`, `"tv movie"`) to exact Qdrant payload names (`"Crime"`, `"Science Fiction"`, `"TV Movie"`) and drop non-TMDB subgenres (`"heist"`, `"giallo"`) instead of failing case-sensitive `MatchAny` filters with `0` hits; restores `scripts/warm_showcase.py` from `4/6` to `6/6` (`heist70/es`: `11` results, `heist70/en`: `9` results, led by *The Sting*, *Le Cercle Rouge*, *The Taking of Pelham One Two Three*).
  - Removed unused `OPENAI_API_KEY` from `docker-compose.yml`, added `GEMINI_API_KEY` passthrough to `docker-compose.prod.yml`, and updated the Gemini comment in `.env.example`.
- **Adaptive clustering (`G8_adaptive_015`), proportional dynamic anchors & Groq cluster labels (`feature/clusters-and-dynamic-anchors`):**
  - Replaced uncentered raw K-Means + `<5` cluster drop in `backend/services/clustering_service.py` with centered embeddings (`X_c = normalize(X - mean(X))`), size-adaptive IDF genre tie-breaking (`0.0` for `n < 40`, linear ramp to `0.15` at `n >= 120`), size-aware cosine silhouette bounds (`[k_min..k_max]`), and nearest-centroid merging (`min_size = 5 if n >= 20 else 3`). Across a 14-profile benchmark (`n=12..1,165`), mean `ARI` improved `0.7218 -> 0.9257` and `NMI` `0.7492 -> 0.9318` with `0` misfits and `0` dropped films.
  - Fixed index-alignment bug in `_compute_kmeans_weights` (affecting `6` unrated/unliked rewatch rows in `sabela`) and normalized unrated likes in `_score_rated_rows` to `4.5★` (`0.80`) without stacking an extra heart boost above explicit `5.0★` ratings (`1.00`).
  - Upgraded Signal A (`get_user_centric_recommendations`) to dynamic cluster-proportional anchors (`N = clamp(round(sqrt(pos)*0.85), 7, 15)`, `size**0.75` importance, max `1` anchor per `collection_id`), soft consensus weighting (`+20%` per confirming anchor, capped at `+60%`), and `apply_proportional_cluster_cap` (preserving dominant 80%-cluster representation while capping multi-cluster monopolies).
  - Upgraded `generate_cluster_label` prompt on the free Groq chain to forbid generic meta-adjectives (`Critically Acclaimed`, `Mainstream`, `Masterpiece`) and added 1s spacing in `backend/scripts/reset_profiles.py`; all `26` clusters across `bbgkepler`, `braisbg`, `sabela`, `guest_08ea65bf`, and `guest_b6f5bd18` re-labeled cleanly with `0` fallbacks.
  - Added `backend/tests/test_clusters_and_dynamic_anchors.py` (7 hermetic tests); verified `pytest -q` (`683 passed, 46 deselected`), `tsc --noEmit` exit `0`, and live Trident audit (`braisbg mean_max_cos 0.7645 -> 0.7925`, `sabela avg_vbs 73.05 -> 81.39`, `bbgkepler mean_max_cos 0.8043 -> 0.8088`, `0` leaks).
- **Full-catalog Gemini Batch v3.2 + GPU P2 re-embed & ingestion hardening (`feature/gemini-batch-and-p2-norm`):**
  - Enriched `21,685` films with `gemini-3.8-flash` (Prompt v3.2, `$14.96` covered by Developer Program credits, `0` errors), re-encoded `21,712` embeddings on RTX 3060 (`171.57s`, `1.000000` FP32 parity) with P2 text normalization + Qdrant upsert, and recomputed `21,713` mood axes (`0` missing).
  - Unified Gemini `gemini-3.8-flash` Prompt v3.2 enrichment across live ingest (`movie_factory.py`, `upload_pipeline.py`) and maintenance/backfill (`cinematic_enricher.py`, `check_embeddings.py`, `maintenance_orchestrator.py`, `enrich_vectors.py`), enforced Qdrant-before-commit in `seed_db.py`, and fixed `close_shared_redis()` calls in `reset_profiles.py` and `maintenance_orchestrator.py`.
  - Hardened Letterboxd → TMDB matching and sync (`data_processor.py`, `upload_pipeline.py`, `tmdb_client.py`, `rss_service.py`, `routers/rss.py`): blank-row skip, `raw_letterboxd_uri` preservation, strict `±1` year-drift fallback rejecting undated stubs, removal of same-day `"Phantom Movies"` deletion, and negative slug `"MISS"` guard before fuzzy search.
  - Removed 7 obsolete scripts/fixtures (`backfill_descriptions.py`, `create_qdrant_indexes.py`, `corrections.csv`, `letterboxd_export.zip`, `test_export.zip`, `watched.csv`, `searchbar_cases.py`), recalibrated `tests/fixtures/search_relevance.py` `GRADES`, fixed CWD/stale tests, and added `tests/test_ingestion_and_scripts_hardening.py`. Verified `pytest -q` (`676 passed, 46 deselected`), `tsc --noEmit` exit `0`, and `eval_search.py` (`nDCG@10 = 0.836`, `Recall@20 = 0.610`, `MRR@5 = 0.900`).
- **Signal B (Auteur) scoring, franchise attenuation, vibe alignment & pipeline fixes (`feature/signal-b-and-pipeline-fixes`):**
  - Updated `_director_weight` in `backend/services/recommendation_engine.py` (`5.0★ = 2.5 > 4.5★ = 2.0`), replaced unfloored 730d recency decay + flat `> 3` `saga_penalty` in `_compute_person_scores` (`backend/services/recommendation_service.py`) with 1095d decay floored at `0.55`, median neutral decay for undated rows, `is_liked` boost (`+0.25` or `4.5★` when unrated), and per-`collection_id` diminishing returns (`0.5 ** idx`).
  - Added vectorized favorite-vibe alignment (`AUTEUR_VIBE_MIN_SIM = 0.65`, `AUTEUR_VBS_BLEND = 0.65`) and `ANTI_VECTOR_DEMOTE_FACTOR` demotion to `_compute_auteur_signal_raw` (`backend/services/recommendation_service.py`).
  - Derived `release_date_es`/`us`/`ww` inside `MovieFactory.build_movie`, added factual-grounding guard to `cinematic_enricher.py`, and fixed `maintenance_orchestrator.py` Phase 3 (`<100`-char overview stamps `1.0`), Phase 4 (now encodes + upserts to Qdrant with `_qdrant_payload`), and new Phase 14 (`mdblist_sync`).
  - Added `backend/tests/test_signal_b_and_pipeline.py` (6 tests); verified `pytest -q` (`663 passed`), `tsc --noEmit` exit `0`, and live HTTP `200` across `:8000/health`, `:3000`, and `/api/directors/Christopher%20Nolan`.

### Security
- **Rate-limiter proxy trust (`M-1`), frontend CSP (`M-2`), restore hardening (`L-4`) & prod cleanup cron (`feature/block-a-security-infra`):**
  - Hardened `backend/limiter.py` (`client_ip`) to honor `CF-Connecting-IP` and rightmost untrusted `X-Forwarded-For` hops only when `request.client.host` matches `TRUSTED_PROXY_CIDRS` (defaulting to loopback + RFC1918/Docker bridges), with `CLIENT_IP_PREFER_XFF` toggle for Vercel rewrite deployments exposed across `docker-compose.yml`, `docker-compose.prod.yml`, and `.env.example`.
  - Added a strict Clerk-aware `Content-Security-Policy` header (`script-src`, `connect-src`, `img-src`, `worker-src`, `frame-src`, `frame-ancestors 'none'`, `object-src 'none'`, dynamic Clerk FAPI origin from `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`) in `frontend/next.config.js`.
  - Hardened `backend/scripts/restore_manager.py` and `backend/scripts/backup_manager.py` with PostgreSQL identifier/host allowlists, safe `DATABASE_URL` parsing via `urllib.parse.urlparse`, `psql -v target_db=...` variable binding instead of SQL string interpolation, HTTP timeouts, and Zip Slip traversal guards (`safe_extract_zip`).
  - Added daily `cleanup_anonymous_users` job (`03:00 UTC`) in `backend/scheduler.py` gated strictly to `ENVIRONMENT=production` so local dev benchmark guests remain untouched.
  - Added `backend/tests/test_block_a_security.py` (11 hermetic tests); verified `pytest -q` (`697 passed, 46 deselected`), `security_audit.py` (`0` vulnerabilities, `0` ignored), `tsc --noEmit`, `pnpm build` (`25/25`), `pnpm audit` (`0` high/critical), and fresh full backup `vectorbox_backup_20261215_214851.zip` (`157.07 MB`).

- **ML stack upgrade (`IGNORED = []`) & `pip` → `uv` migration (`feature/ml-upgrade-and-uv`):**
  - Upgraded `torch` (`2.10.0+cpu` → `2.15.0+cpu`), `transformers` (`4.57.6` → `5.27.1`), and `sentence-transformers` (`5.6.1` → `6.3.0`) after verifying `1.000000` cosine parity on real catalog films against Qdrant (zero vector drift, no re-embedding needed).
  - Emptied `IGNORED = []` in `backend/scripts/security_audit.py` (clearing all 8 previously deferred ML CVEs) and updated `.github/dependabot.yml` (`sentence-transformers` ignore `>=7`).
  - Migrated `backend/Dockerfile`, `.github/workflows/ci.yml` (`astral-sh/setup-uv@v5`), `backend/pip.conf`, and lock compilation to `uv 0.13.15` (`149` hash-pinned packages in `requirements.lock`; resolution `2.43s`, Docker install stage `20.7s`). Verified `security_audit.py` exit `0` (`0` vulnerabilities, `0` ignored), `pytest -q` (`657 passed`), live 10-film embedding parity (`cos_min=1.0`), `tsc --noEmit` exit `0`, `pnpm audit` exit `0`, and live HTTP `200` (`/health`, `:3000`, `/api/directors/Christopher%20Nolan`).

- **Remove `orjson` & unused backend dependencies (`feature/dep-security-cleanup`):**
  - Replaced `orjson` with Python stdlib `json` across `backend/routers/directors.py`, `backend/services/omdb_client.py`, and `backend/services/tmdb_client.py` (plus `backend/tests/test_director_cache_split.py`) to eliminate 3 unpatched `orjson` CVEs (`PYSEC-2026-4403`, `4405`, `4406`) without suppressing advisories.
  - Replaced `fastapi[all]==0.162.0` in `backend/requirements.txt` with explicit minimal dependencies (`fastapi==0.162.0`, `uvicorn[standard]==0.41.0`, `httpx[http2]==0.28.1`, `itsdangerous==2.2.0`, `sqlalchemy[asyncio]==2.1.6`), removed 5 unused direct packages (`orjson`, `pillow`, `playwright`, `groq`, `pydantic-settings`), dropped `pydantic[email]` + `dnspython`, and recompiled `backend/requirements.lock` (`155 -> 143` locked packages) while preserving ML encoder pins (`torch==2.10.0+cpu`, `transformers==4.57.6`, `sentence-transformers==5.6.1`).
  - Removed 4 dead suppressions (`diskcache`, `torchvision` CPU false positives) from `IGNORED` in `backend/scripts/security_audit.py`. Verified `security_audit.py` exit `0` (`0` vulnerabilities), `pytest -q` (`648 passed`), `tsc --noEmit` exit `0`, and `pnpm audit` exit `0`.

- **Frontend Dockerfile, Dependabot & CI hermeticity (`feature/infra-ci-hygiene`):**
  - Aligned `frontend/Dockerfile` with `.github/workflows/ci.yml` (`node:24-alpine`, `pnpm@12`, `pnpm install --frozen-lockfile`, key-value `ENV` instructions).
  - Removed obsolete package ignores (`fastapi[all]`, `groq`, `bcrypt`) from `.github/dependabot.yml`.
  - Fixed `test_watchlist_index_route_requires_auth_and_shapes_items` (`backend/tests/test_block3_features.py`) to disable `slowapi`'s Redis limiter during hermetic test execution (`3 passed` with unreachable `REDIS_URL`).

### Added
- **Free TMDB `/movie/{id}` extended metadata (`feature/block-b-tmdb-extended-metadata`):**
  - Added 7 nullable columns + GIN/partial indexes (`production_companies`, `writers`, `composers`, `cinematographers`, `BIGINT` `budget`/`revenue`, curated JSONB `videos`) and widened `cast` from top-3 to top-8 (`backend/alembic/versions/b6c7d8e9f0a1_add_tmdb_extended_metadata.py`, `backend/models/database.py`).
  - Added pure `extract_extended_tmdb_metadata` & `pick_primary_trailer_key` in `backend/services/tmdb_client.py` (appending `,videos` on `append_to_response` for 0 extra TMDB calls; cache key `tmdb:movie:v2:{id}`), wired into `MovieFactory.build_movie`, `refresh_metadata.refresh_movie`, and `enrich_vectors.py`.
  - Added `production_companies` to `QdrantPayload`, `qdrant_payload()`, `QdrantService.init_payload_indexes`, and `QdrantService.search_similar` (`MatchAny`), and exposed all new fields plus `trailer_key` and stored `letterboxd_rating`/`letterboxd_vote_count` on `GET /api/movies/{tmdb_id}` (`backend/routers/movies.py`).
  - Added resumable CLI `backend/scripts/backfill_tmdb_extended.py` with Qdrant `OverwritePayloadOperation` sync; live smoke backfill of top 200 films updated `200/200` (`12.96s`, `0` failures, `200` studios/trailers/budgets/revenues, `192` composers, `191` cinematographers, `avg_cast_len = 7.99`, `4` `BIGINT` revenues >2.14B), verified `check_integrity.py --no-vectors` `ok: True`, `GET /api/movies/27205` HTTP `200`, `tsc --noEmit` exit `0`, and `pytest -q` (`702 passed, 46 deselected`).

- **MDBList Letterboxd ratings ingestion (`feature/mdblist-ingestion`):**
  - Added nullable `letterboxd_rating`, `letterboxd_vote_count`, and `mdblist_synced_at` columns (plus partial unsynced index `ix_movies_mdblist_unsynced`) via Alembic migration `a5b6c7d8e9f0` (`backend/models/database.py`).
  - Added async `MDBListClient` (`backend/services/mdblist_client.py`) with 0–5/0–10 Letterboxd batch scale disambiguation, quota header parsing, HTTP 429 guard, zero secret logging, and CLI backfill script `backend/scripts/sync_mdblist_ratings.py` (VBS v2 unchanged until backfill coverage is ready).
- **Block 3 — Watchlist instant client search, Letterboxd `review` surfacing, Clerk global ACID skin, MOTN v4 expansion & TMDB CDN image loader (December 2026):**
  - Added Postgres-only `GET /api/recommendations/watchlist/index` (0 TMDB calls, `.limit(2000)`) paired with accent-folded client ranking (`frontend/lib/watchlist-search.ts`) and live instant search UI in `frontend/components/watchlist-view.tsx`.
  - Surfaced private Letterboxd `review` notes in `GET /api/movies/{tmdb_id}` (`_user_state`), `frontend/app/(app)/movie/[id]/page.tsx`, and `frontend/components/quick-look.tsx` (alongside watched badge + `+ watchlist` visibility per `E025`), and updated `frontend/app/privacy/page.tsx` (`December 7, 2026`) for reviews, `vb_anon_session`, Clerk IDs, and K-Means/medoid clustering.
  - Extracted Core 3 `clerkAcidAppearance` (`frontend/lib/clerk-appearance.ts`) and wired it into `ClerkProvider` (`frontend/app/layout.tsx`) to style global `<UserButton>`/`<UserProfile>` popovers/modals alongside `/login` and `/register`.
  - Added off-request MovieOfTheNight v4 endpoints (`fetch_top_shows`, `fetch_country_services` with shared quota header tracking) to `backend/services/streaming_availability_client.py`.
  - Switched `frontend/next.config.js` to a direct TMDB bucket CDN loader (`frontend/lib/tmdb-image-loader.ts`) bypassing runtime `/_next/image` optimization overhead.
- **Frontend UI polish, WCAG 2.2 accessibility, SEO & CWV pass (`feature/ui-impeccable-polish`):**
  - Added `frontend/hooks/useDialogA11y.ts` with top-of-stack `Escape` handling, focus trapping, and focus restoration across `QuickLook`, `MagicBoxModal`, `BottomSheet`, `ShareCardModal`, `PairCardModal`, `AppTooltip`/`InfoTooltip`, `ProgressModal`, and `OnboardingSearchModal`.
  - Added SEO metadata (`metadataBase`, OpenGraph, Twitter card, JSON-LD `WebApplication` on `/`) plus `frontend/app/robots.ts` and `frontend/app/sitemap.ts` (`25/25` Next.js build routes).
- **Crypto-agility & post-quantum deployment posture ([docs/CRYPTO_POSTURE.md](docs/CRYPTO_POSTURE.md)):**
  - Clerk JWKS key resolution now uses `jwt.PyJWK(key)` instead of hardcoding RSA, and accepted
    algorithms move to `CLERK_JWT_ALGORITHMS` (default `RS256`), refusing `none`, `HS*`, and
    symmetric `kty="oct"` keys to block algorithm-confusion vectors.
  - Guest session cookie (`vb_anon_session`) upgrades outgoing signatures to HMAC-SHA256 while
    continuing to verify active SHA-1 cookies, and supports zero-downtime key rotation via
    `ANON_SESSION_SECRET` + `ANON_SESSION_SECRET_FALLBACKS`.
  - Documented the project's CBOM, key/algorithm rotation runbooks, and reverse-proxy PQC
    guidelines (`X25519MLKEM768` + larger header buffers for future PQC JWTs).

### Changed
- **VBS v3-B (Letterboxd) & Trident v3.1 (`feature/vbs-v3-trident-v31`):**
  - Updated `OMDbClient.calculate_vectorbox_score` and `score_row` (`backend/services/omdb_client.py`, `backend/models/external_schemas.py`) to integrate `letterboxd_rating` / `letterboxd_vote_count` (`40% Letterboxd / 25% IMDb / 20% Metacritic / 15% TMDB`, catalog priors `LB_P05=2.3 / P90=3.9 / P99=4.3`, `LB_PRIOR_M=2000`, `C=3.32`), expanding `CROWD_SOURCES` to `("imdb", "tmdb", "letterboxd")` (`>=2` crowd sources → `1.00`, else `0.85`). Recalculated all `21,713` films (`20,040` updated, `0` cleared, `+2.32` avg delta) and synced PG↔Qdrant payloads (`21,713/21,713`).
  - Upgraded Trident hybrid ranking (`backend/services/recommendation_service.py`, `backend/services/recommendation_engine.py`): switched RRF to `TRIDENT_RRF_K = 20`, raised Trident's quality floor to `TRIDENT_MIN_QUALITY_SCORE = 62`, lowered Signal A `min_audience_gate` to `G2` (`tmdb>=200 OR imdb>=2000 OR letterboxd>=1500`), added `R2` anti-monopoly (`max 1` film per director and `max 3` pure-auteur items in `Picked For You`), added `R3` deterministic daily anchored rotation (`#1–#3` fixed, `#4–#10` sampled from Top-16), and added `Movie.is_upcoming.is_(False)` to `_MOVIE_QUALITY_GATE`.
- **Trident v3 — Likes + recency (`L2`), soft quality curve + normalized MMR (`M2_soft_sig_k60`), and multi-platform audience gate (December 2026):**
  - Replaced SQL-only Signal C ordering with `RecommendationService._select_signal_c_seeds` (`4.5★` theoretical rating for unrated likes, `+0.25` boost when paired with a numeric rating, `1095d` recency half-life with `0.55` floor).
  - Updated `RecommendationService.hybrid_reranking` (`backend/services/recommendation_service.py`) to apply a soft sigmoid multiplier (`0.65 + 0.35 * sigmoid(vbs)`, `~1.4x` across `VBS 55..90`) and normalize candidate scores to `[0.0, 1.0]` prior to `mmr_rerank`.
  - Replaced Signal A's `min_vote_count: 500` gate with multi-platform `min_audience_gate` (`tmdb >= 500 OR imdb >= 5000 OR letterboxd >= 5000`) backed by new Qdrant payload fields & integer indexes (`imdb_vote_count`, `letterboxd_vote_count`, `letterboxd_rating` synced across all `21,713` Qdrant points after full MDBList backfill: `21,713` synced, `20,031` with Letterboxd scores, expanding the `VBS >= 55` Signal A pool from `4,667` to `9,156` films including `1,366` rescued by Letterboxd votes alone).

### Fixed
- **Trident v3 — Signal C P0 seed ordering fix (December 2026):**
  - Added `.nullslast()` to `desc(UserRating.rating)` and tied-liked preference (`desc(UserRating.is_liked).nullslast()`) in `RecommendationService._compute_crowd_signal_raw` (`backend/services/recommendation_service.py`) so unrated `is_liked=True` rows no longer sort ahead of 5★ ratings in PostgreSQL `DESC` (`NULLS FIRST`) and hijack Signal C seeds (`8/8` on user `1844`, `4/8` on user `210`).
- **Block 2B — Onboarding gating, Groq token efficiency, search quality & feed hot-path optimization (December 2026):**
  - Required real taste signals (`rating IS NOT NULL OR is_liked IS TRUE`) instead of bare watchlist additions in `onboarding_service.maybe_complete_onboarding` and `routers/onboarding.py` (`rate_movie`, `remove_carousel_rating`).
  - Slashed Magic Box parser prompt + tool schema size by `46.5%` (`9,219 -> 4,936` chars; `2,304 -> 1,234` est. tokens), added a constraint-partitioned in-RAM Gemma semantic intent cache (`cosine > 0.96`), added deterministic PG/syntax fast-paths (`try_parse_simple_intent`, `_try_director_fast_path`), gated exact-title/TMDB lookups with `_could_be_exact_title()`, and added multi-film JSON batching (`generate_cinematic_descriptions_batch`, `--llm-batch-size 5`) in `cinematic_enricher` / `enrich_vectors.py`.
  - Fixed `/similar/multi` partial-average score inversion (`compute_multi_seed_scores` computes mean cosine across all query vectors), gated candidate quality & `is_low_confidence` (`E102`) before `RELAXED_MIN_ROW` and preserved lexical matching on relaxation, unified `popularity_vibe` thresholds in `QdrantService` (`BLOCKBUSTER_MIN_VOTES=3000`, `HIDDEN_GEM_MAX_VOTES=2500`, `HIDDEN_GEM_MIN_RATING=6.5`), and achieved `bm25.payload_text` ↔ `movie_text` parity (`original_title`, `collection_name`, `cinematic_description`).
  - Added lazy per-feed `FeedUserContext` (`get_excluded_id_sets` single query, shared `anti_vector` / `user_center_vector` / `genre_preferences`), removed the BYW double `get_vectors_batch`, stripped transient `exclude_ids` from `signal_cache` hash keys, replaced `ORDER BY func.random()` discovery queries with Redis-pooled sampling (`_sample_cached_movie_ids`), vectorized MMR and cosine scoring (`batch_cosine_similarities`), consolidated remaining `from_url()` clients (`tmdb_client`, `omdb_client`, `task_store`) onto `get_shared_redis()`, added stale-while-revalidate background refresh to `ProviderService.get_providers_batch`, raised unrated `is_liked=True` anchor weighting (`3.5 -> 4.5`) while deduplicating `GENERIC_GENRES`, and added 7 measured Qdrant payload indexes cutting p50 query latencies by `33%–89%` (`genres` `72.20 -> 48.02ms`, `keywords` `27.74 -> 3.50ms`).
- **UI audit & ACID brutalist polish (December 2026):**
  - Fixed P0/P1 accessibility & theming bugs: gated desktop `AppTooltip` auto-open off mobile (`info-tooltip.tsx`) and replaced its `left-[320px]`/`backdrop-blur-sm`/emojis with `left-[200px]`/`left-[72px]`, flat scrim, and Lucide icons; fixed `/you` `VectorBand` canvas font template literal; eliminated nested interactive elements in `MovieCard` (stretched `<Link>` sibling + `React.memo`), `MagicBoxTitleResults`, `WatchlistView`, `RightConsole`, and `OnboardingSearchModal`; added `<main>` + skip-link in `AppShell` and `<h1>` on `/feed`.
  - Fixed contrast & ACID token drift: raised `blood` `--primary` (`oklch(0.63 0.25 25)`), flipped `magenta` `--primary-ink` to dark ink, lightened `--accent-purple` (`oklch(0.68 0.22 290)`), updated `clerkAcidAppearance` (`#050505`/`!text-fg-2` eliminating 4 `1.2:1–1.3:1` Clerk contrast findings on `/login`), removed `text-fg-3/70`, `#5cdb95`, `bg-zinc-900`, `scale-105`, `rounded-full`, soft glow shadows, and faux-italic mono classes; wrapped root in `<MotionConfig reducedMotion="user">`.
  - Eliminated wasted client work & stale state: memoized `ShellProvider` and `LanguageProvider`, bypassed redundant auth/users/onboarding re-fetches across route transitions, mounted `FeedHero` only on `lg+`, replaced idle 60fps `requestAnimationFrame` + `shadowBlur` on `/space` with on-demand redraw, reset `onWatchlist` across film switches, clamped `FilterForm` year sliders, surfaced inline action errors, and reached 1:1 `en.json`/`es.json` parity (`680` leaf keys).
- **Block 2A — Search calibration, backend speed & remaining security hardening (December 2026):**
  - Switched `OMDbClient` to `https://www.omdbapi.com/`, enforced `^[A-Za-z]{2}$` `country_code` validation across `/recommendations/feed`, `/watchlist/random`, `/random-row`, `/hidden-gems`, and `/similar` routes, and normalized `country_code.upper()` inside `ProviderService`.
  - Fixed `QdrantService.init_collection()` to declare `sparse_vectors_config={"lexical": SparseVectorParams(modifier=Modifier.IDF)}` for fresh/CI collections; switched `/similar` & `/similar/multi` to calibrated `normalize_film_similarity_score()`, `None` on TMDB fallback instead of fabricated `85`, and `_SIMILAR_GATE`; enforced `is_excluded` in `movie_passes_post_filter()`; and encoded Magic Box queries directly via `text_override=intent.semantic_query` without appending `"Genres: ..."`.
  - Batched warm feed cache reads via single Redis `MGET` before PG/Qdrant pre-fetch in `FeedService.get_main_feed()`, fixed `TMDBClient._rate_limit()` lock slot serialization + semaphore concurrency, moved `/similar/{tmdb_id}` and `/rss/group/vibe` providers onto batched `ProviderService.get_providers_batch()`, collapsed `/directors/{name}` `_build_public` from 3 catalogue queries into 1 (+ `tmdb_id IN (...)` fast-path for `_build_library`), skipped the redundant `EXISTS(UserRating)` query on `get_current_user` outside `/api/auth/me`, enabled `GZipMiddleware`, and added Alembic migration `z4a5b6c7d8e9` with GIN, `pg_trgm`, partial `is_upcoming`, and `movie_availability` indexes.
- **Audit & hygiene hardening (December 2026):**
  - Blocked pre-link email takeover in Clerk auto-provisioning (`_create_clerk_user`), added streaming ZIP entry/total decompression byte caps ignoring spoofed `ZipInfo` headers (`50 MB` entry / `100 MB` total), rejected `forced_intent` on `POST /natural` (`PublicSearchRequest(extra="forbid")`), isolated Tier-2 LLM user queries from system prompts, stopped closing the shared `TMDBClient` singleton after upload background enrichment, failed closed on unowned background task status lookups, validated `country_code`/`lang`/`sort`/`exclude_ids`/`boxd.it` SSRF inputs, and suppressed raw exception details in fallback parser strings.
  - Upgraded `filelock` (`4.2.7` → `4.3.3` in `requirements.lock` + rebuilt backend image) to clear 30 newly disclosed CVEs reported by `pip-audit`.
  - Fixed Magic Box streaming provider lookup to translate TMDB IDs into internal PostgreSQL `Movie.id` keys and apply `filter_es_providers` only for `ES` instead of all regions.
  - Fixed Magic Box keyboard navigation double-firing (`ArrowDown`/`ArrowUp`/`Enter`) and enabled `Escape` closing even with empty results, fixed the canvas font template string on `/space`, forwarded localized Spanish titles (`title_es`) and `priority` image hints on carousel/watchlist cards with accurate `sizes`, removed `any` in `LanguageProvider`, enforced `https://` links in `WebWatchesPanel`, and URL-encoded dynamic segments in `lib/api.ts`.
  - Offloaded `normalize(X)` and `calculate_optimal_clusters` alongside K-Means fitting onto the executor thread, reused pooled `AsyncOpenAI` and Redis (`profile_cache`, 30-day TTL on guest state keys) clients with shutdown cleanup, retrieved vectors without full payloads or sparse vectors in `get_vector`/`get_vectors_batch`, consolidated duplicate feed-cache invalidators into `cache_service.invalidate_user_cache`, reordered the backend `Dockerfile` so `download_model.py` caches cleanly ahead of `COPY . .`, and retired dead `trakt_client` code.

- **An import no longer removes what it could not match.** A finished ZIP import deleted every
  row it had not touched, and a full watchlist sync took off the list every film it had not
  resolved. Both included films the source still named but that found no match that time (a
  blocked Letterboxd page, a title tie): one failed lookup removed a rating or a watchlist
  entry the user never touched. Those are now kept, and the import says how many films it could
  not match.
- **The latest diary entry decides, not the last one read.** The Letterboxd feed lists newest
  first, so when a film had two entries (a rewatch with a new rating), the older one was
  processed last and its rating, review and like won. An entry now counts only when it is
  the most recent viewing known, and one logged without stars no longer wipes the rating. A
  full ZIP export still replaces everything, empty fields included: it is the complete state
  of Letterboxd, so un-rating a film there reaches VectorBox.
- **The watchlist button no longer removes the like**, and re-rating a film in the app no longer
  replaces its diary date with today's.
- **Films added to the watchlist from the app stay there.** They were stored like Letterboxd
  rows, so the next import or full sync removed them as "no longer on Letterboxd".
- **Two imports of the same new film at once** no longer drop one user's rating for it.
- **Signing in keeps what you did as a guest.** A film both the guest session and the account
  had kept only the account's version, so a rating or a "not interested" given as a guest was
  lost if the account had the film on its watchlist. The two are now merged.
- **Every way of signing in brings the guest's ratings along.** Only signing up (and the
  carousel's own button) claimed the guest session; signing in from the landing, the guest
  feed or the demo pages left the ratings behind. After signing in, the first feed no longer
  shows the account's old cached sections, and the clusters are rebuilt with the new ratings.
- **A guest is kept for 30 days from the last visit**, not from the first: a guest still
  rating films on day 31 silently started over with nothing.
- **Undo in the rating carousel removes the rating.** It only stepped back on screen, so a film
  rated by mistake and then skipped stayed rated (and liked).
- **The carousel counter is right** after rating from the search, and an account with fewer
  than 15 ratings sees how many it has left instead of a "back to feed" that led back to the
  carousel.
- **The carousel search finds films typed without accents or by their Spanish title**
  ("Amelie", "El viaje de Chihiro").
- **The landing shows its content without waiting for the sign-in library**, says when the demo
  is down instead of "too many queries", and says when your own search fails.
- **Guest pages are translated and fit a phone**: the demo pages, the guest feed's header and
  hero (whose account-only actions now lead to creating one), the tags page and the sign-in
  link no longer overflow or wrap at 375 px.
- **A metadata refresh on a day OMDb fails** no longer writes a degraded quality score; the
  score is computed from the stored values in every path.
- **The shorts setting now reaches every row.** «Picked For You», «From Your Favorite Directors»
  and the cult actor row never received it and filtered by quality score alone, which also
  skipped excluded and adult titles. Measured on the real feed with shorts off, one profile's
  directors row served *Doodlebug* (3 min) and *Vincent* (6 min); after the fix, none.
- **«More like this» applies the catalogue gate.** It filtered by score, votes and poster, so a
  non-film (a wrestling event, an untitled unreleased sequel) could follow its neighbours in.
  Shorts stay allowed there: the question starts from a film the user picked.
- **Group recommendations** keep films whose runtime is unknown (40 with a usable score were
  dropped as if they were shorts) and leave out excluded and adult titles.
- **«Available on your services»** looks at the best 200 of a long watchlist, not an arbitrary
  200 chosen by the database.
- **A film no service carries anywhere is remembered as such.** It used to read as a failed
  request, so every view asked TMDB about it again.
- **The post-upload enrichment can no longer be dropped half-way**: its background task was held
  by nothing and could be garbage-collected while waiting.
- **A runtime limit no longer lets in films of unknown length.** TMDB gives 0 minutes when it
  does not know, and «at most 90 minutes» read that as short in the feed, the Magic Box and the
  watchlist (20 films above the quality bar); group sessions already left them out.
- **«Why this film» explains from your best-rated films**, not from the last 300 rows imported.
  For a 1,737-film library those 300 held 26 of its 275 films rated 4.5★ or more. The taste map
  now keeps the films watched and added most recently, by diary date and watchlist position.
- **The Letterboxd export of films marked in the app no longer invents a watch date.** It wrote
  the day the film was marked, which Letterboxd logs as a diary entry: one account would have
  got 47 entries on the same day. The films are now exported as watched, without a date.
- **«Available on your services» no longer ranks a film with no quality score by TMDB's average
  alone**: a single 10/10 vote put one at the top. Those films now come last.
- **«Why this film» no longer calls a film under-watched** because it lacks an IMDb vote count;
  the TMDB count is scaled as the profile already does.
- **The film page no longer shows "TMDB 0/10"** for the 961 films nobody has voted on at TMDB.
- **`BACKEND_URL` rewrite target no longer breaks when passed a base URL** (`next.config.js`
  normalizes both base URLs and `/api/:path*` targets).
- **The mobile bottom sheet (`BottomSheet`) now closes on `Escape`** for keyboard accessibility.

### Security
- **Next.js `16.4.3` → `16.4.6`:** closes all 7 moderate Next.js advisories (`<=16.4.4`) and
  eliminates `SecurityFatalError` during `next build`.

### Changed
- **Maintenance computes mood for the whole catalogue** (new phase 13). No phase did, so every
  film added since the last manual run was invisible to the five mood filters.
- The development `docker-compose.yml` binds the frontend to `127.0.0.1`, like the backend. On
  `0.0.0.0` it proxied the whole API to the local network.

### Security
- `dnspython` 2.9.2 and `soupsieve` 4.1.3 (a major version; `beautifulsoup4` accepts it), for five
  advisories published after 3.2.1. `requirements.lock` is recompiled moving only those two, and
  the image has to be rebuilt (`docker compose build backend`). Installed: 559 hermetic tests and
  `pip-audit` clean.

## [3.2.1] — 2026-11-09

PATCH: dependencies only. No API changes. The backend lock changed, so the image has to be rebuilt
(`docker compose build backend`).

### Changed
- **Dependencies, from the Dependabot PRs of 2026-11-03, tested beyond what CI could see.**
  - **Frontend:**
    - TypeScript 7.0, `@types/node` 26, framer-motion 14;
    - the group with Clerk 7.9, React 19.3, React Query 5.105, Lucide 1.65 and Radix.

    Gates green, plus a pass in the browser at 375 px: landing, onboarding, feed, inline
    inspector, filter sheet (it opens, and closes in 0.7–1.1 s by its handle or its backdrop),
    «why this film», and the watchlist scope. No console errors.
  - **Backend:**
    - FastAPI 0.162, SQLAlchemy 2.1, Pydantic 2.14, openai 2.54, instructor 1.17, asyncpg 0.32;
    - raised floors for `python-dotenv`, `requests`, `mako` and `playwright`.

    `requirements.lock` is recompiled with hashes. Those PRs changed only `requirements.txt`, and
    since CI and the image install the lock, their green had tested none of it. Installed for
    real: 547 hermetic tests, the integration suite (34 passed, 7 skipped) and `pip-audit`
    clean. `diskcache`, which carried an advisory with no fix, is gone from the tree.
  - **Not upgraded:** `qdrant-client`, which moves with the Qdrant server it talks to.
- **Dependabot proposes `sentence-transformers` patches again.** Its ignore rule said `>=4` while
  the project is on 5, which excluded every update. It now ignores only the next major (`>=6`):
  changing the encoder means re-embedding the catalogue.

## [3.2.0] — 2026-11-08

MINOR: the import matches each film by what it is, and a new integrity check runs as maintenance
phase 12. No API changes.

The data these fixes protect was repaired by hand on 2026-11-03, before this release:
- 1,451 vectors re-encoded from their description;
- every Qdrant payload rewritten from Postgres;
- 20 library ratings moved to the film they were, and 20 removed (series, and one empty row,
  matched as films);
- clusters, mood axes and the neighbour table rebuilt.

- **Frontend Dockerfile, Dependabot & CI hermeticity (`feature/infra-ci-hygiene`):**
  - Aligned `frontend/Dockerfile` with `.github/workflows/ci.yml` (`node:24-alpine`, `pnpm@12`, `pnpm install --frozen-lockfile`, key-value `ENV` instructions).
  - Removed obsolete package ignores (`fastapi[all]`, `groq`, `bcrypt`) from `.github/dependabot.yml`.
  - Fixed `test_watchlist_index_route_requires_auth_and_shapes_items` (`backend/tests/test_block3_features.py`) to disable `slowapi`'s Redis limiter during hermetic test execution (`3 passed` with unreachable `REDIS_URL`).

### Added
- **`scripts/check_integrity.py` and maintenance phase 12.** Offline check of what the 2026-11-03
  audit found broken without a single error:
  - every Qdrant payload against `qdrant_payload(row)`;
  - every library film's vector, plus a sample of the rest, against the text production embeds
    today;
  - every Letterboxd URI against its row.

  It exits 1 while anything is off; `--repair` regenerates payloads and dense vectors from their
  source. The phase runs it after phases 3 and 4 (4 wrote descriptions without re-embedding) and
  before the re-cluster.

### Changed
- **The ZIP import asks Letterboxd when TMDB cannot tell which film a row is.** Two cases trigger
  it: no title matches, or several films share the title and year. The import then resolves the
  row's own Letterboxd link to its TMDB id: one request at a time, paced, cached 30 days, with no
  user data in it. Over the 889 library links checked on 2026-11-03, 20 were wrong, almost all
  Spanish or Galician films matched to a more popular English namesake (*As bestas* had become
  *Fantastic Beasts: The Secrets of Dumbledore*), plus series matched to whatever shared their
  name. A series page carries no TMDB id, so it now stays out of the library instead of coming in
  as a different film.

### Changed
- **VBS v3-B (Letterboxd) & Trident v3.1 (`feature/vbs-v3-trident-v31`):**
  - Updated `OMDbClient.calculate_vectorbox_score` and `score_row` (`backend/services/omdb_client.py`, `backend/models/external_schemas.py`) to integrate `letterboxd_rating` / `letterboxd_vote_count` (`40% Letterboxd / 25% IMDb / 20% Metacritic / 15% TMDB`, catalog priors `LB_P05=2.3 / P90=3.9 / P99=4.3`, `LB_PRIOR_M=2000`, `C=3.32`), expanding `CROWD_SOURCES` to `("imdb", "tmdb", "letterboxd")` (`>=2` crowd sources → `1.00`, else `0.85`). Recalculated all `21,713` films (`20,040` updated, `0` cleared, `+2.32` avg delta) and synced PG↔Qdrant payloads (`21,713/21,713`).
  - Upgraded Trident hybrid ranking (`backend/services/recommendation_service.py`, `backend/services/recommendation_engine.py`): switched RRF to `TRIDENT_RRF_K = 20`, raised Trident's quality floor to `TRIDENT_MIN_QUALITY_SCORE = 62`, lowered Signal A `min_audience_gate` to `G2` (`tmdb>=200 OR imdb>=2000 OR letterboxd>=1500`), added `R2` anti-monopoly (`max 1` film per director and `max 3` pure-auteur items in `Picked For You`), added `R3` deterministic daily anchored rotation (`#1–#3` fixed, `#4–#10` sampled from Top-16), and added `Movie.is_upcoming.is_(False)` to `_MOVIE_QUALITY_GATE`.
- **Trident v3 — Likes + recency (`L2`), soft quality curve + normalized MMR (`M2_soft_sig_k60`), and multi-platform audience gate (December 2026):**
  - Replaced SQL-only Signal C ordering with `RecommendationService._select_signal_c_seeds` (`4.5★` theoretical rating for unrated likes, `+0.25` boost when paired with a numeric rating, `1095d` recency half-life with `0.55` floor).
  - Updated `RecommendationService.hybrid_reranking` (`backend/services/recommendation_service.py`) to apply a soft sigmoid multiplier (`0.65 + 0.35 * sigmoid(vbs)`, `~1.4x` across `VBS 55..90`) and normalize candidate scores to `[0.0, 1.0]` prior to `mmr_rerank`.
  - Replaced Signal A's `min_vote_count: 500` gate with multi-platform `min_audience_gate` (`tmdb >= 500 OR imdb >= 5000 OR letterboxd >= 5000`) backed by new Qdrant payload fields & integer indexes (`imdb_vote_count`, `letterboxd_vote_count`, `letterboxd_rating` synced across all `21,713` Qdrant points after full MDBList backfill: `21,713` synced, `20,031` with Letterboxd scores, expanding the `VBS >= 55` Signal A pool from `4,667` to `9,156` films including `1,366` rescued by Letterboxd votes alone).

### Fixed
- **A film in your library could be a different film with a similar title.** Measured on
  2026-11-03: 18 rows of the catalogue carried another film's Letterboxd URI, and 7 ratings from 2
  users pointed at the wrong film. «X-Men» (2000) was the TV special *X-Men: The Mutant Watch*,
  «X2» a webcast, «Here We Are» *We Are Here*. Two causes:
  - TMDB search returned its first, most popular result whatever its title was. The import paths
    (ZIP, RSS, reconcile) now need a title match, the closest year wins among homonyms, and with
    no match the film is left unmatched and logged, instead of matched to something else.
  - A `letterboxd.com/tmdb/N` URI already names the film, but the ZIP import discarded it and
    searched by title. It now uses N.
- **`reconcile_letterboxd_movies.py` could not find this, and its `--fix` made it worse.** It
  searched each film by its own title, so a wrong row found itself; what it did flag were
  homonyms, and `--fix` moved ratings onto the more popular one. It now checks each film against
  its URI, without network.
- **A newly added film was invisible to the country, language, certification and adult filters
  until someone resynced the vector store.** The film factory and the ZIP import's batch wrote the
  Qdrant payload by hand: with the old `rating` key instead of `vote_average`, and without those
  fields. 1,584 points carried `rating` (measured 2026-11-03). Both now use the canonical builder.
  The guard test only watched one way of writing a point, so a new test builds a film through the
  factory and compares its point with the canonical payload.

---

## [3.1.3] — 2026-11-03

PATCH: security and tooling. No API changes.

### Security
- **Two months idle left 52 open Dependabot alerts (7 critical, 21 high) and 84 pip-audit findings
  in 13 packages.** Nothing in the code changed; the advisories landed while the project sat still.
  - Frontend: `next` 16.3.4 → 16.4.3 (three remote-code-execution advisories, two of them
    unauthenticated, fixed in 16.4.1), `axios` → 1.21.0, and the transitive `fast-uri`,
    `follow-redirects`, `sharp`, `source-map-js`, `brace-expansion`, `js-yaml`, `zod` and
    `minimatch`. `next` stops at 16.4.3 on purpose: 16.4.4 was one day old and pnpm's
    minimum-release-age policy rejects it.
  - Backend: `PyJWT` 2.13.0 → 2.15.1, OpenTelemetry 1.44.0 → 1.45.2 (instrumentations 0.65b0 →
    0.66b2), and new or raised floors for `pillow` (13.x, 39 advisories), `aiohttp`, `urllib3`,
    `filelock` (4.x), `anyio`, `certifi`, `dnspython`, `fsspec`, `msgpack` and `multidict`.
    The lock was recompiled from the existing pins: beyond these, only `yarl` (pulled by aiohttp)
    moved and one OpenTelemetry package (`opentelemetry-exporter-otlp-common`) came in.
  - Login was never exposed to the PyJWT algorithm-confusion advisories: it pins
    `algorithms=["RS256"]` and takes the key from Clerk's JWKS. It is upgraded anyway.
  - One new `transformers` advisory (PYSEC-2026-4174) has no published fix. It joins the list
    accepted by ID in `security_audit.py`, next to the others that wait for the encoder upgrade.
  - Measured after the change: `pnpm audit` finds nothing; `security_audit.py` finds nothing, with
    11 advisories accepted by ID (2 more for torch). The hermetic suite passes (523), and so do
    `test_trident_math.py` and `test_es_whitelist.py`. `verify_feed_parallelism.py` fails as it
    always has (9/10).

### Changed
- **CI and the local checks, measured and trimmed.**
  - The pre-commit hook made every commit pay **148 s** for the Python audit, and it needed the
    backend running. `security_audit.py` now passes `--disable-pip`: the lock already pins
    everything with hashes, so pip has nothing to re-resolve. It finds the same 11 accepted
    findings in **11 s**.
  - The hook is gone, and with it husky, lint-staged and ESLint. Next 16 removed `next lint`, and
    the config was in the legacy format, so none of it ran. The audits run in CI.
  - CI backend job:
    - Installs `requirements.lock` with hashes, which is what the image installs. Before, it
      installed `requirements.txt`, which failed and fell back to a subset.
    - Runs the hermetic pytest suite, which had never run in CI, and then the audit.
    - No longer starts the Postgres, Redis and Qdrant services, which no step used.
  - The three scripts CI ran are removed. Two of them tested copies of the functions, defined
    inside the script itself, and `verify_feed_parallelism.py` could not pass. New tests exercise
    the real `reciprocal_rank_fusion`, `calculate_quality_weight` and `filter_es_providers`. Each
    test fails when its function is broken (checked by mutating each one).
  - CI frontend job: pnpm is pinned to 12, and `pnpm audit --audit-level=high` runs after the
    build, so an npm timeout no longer hides the build result.
  - The Playwright job is removed until the e2e harness is rewritten for Clerk. It never ran.
  - Dependabot opens one grouped PR per ecosystem a month, instead of about 12 a week. Security
    updates still open on their own.
  - Measured locally on 2026-11-03: `tsc` 13 s, build 19 s, audit 11 s. pytest gave 529 passed in
    32 s with no environment variables other than a dummy `DATABASE_URL`; without it, collection
    fails. CI itself is unverified until this is pushed.

---

## [3.1.2] — 2026-09-03

PATCH: security only. No API changes.

### Changed
- **VBS v3-B (Letterboxd) & Trident v3.1 (`feature/vbs-v3-trident-v31`):**
  - Updated `OMDbClient.calculate_vectorbox_score` and `score_row` (`backend/services/omdb_client.py`, `backend/models/external_schemas.py`) to integrate `letterboxd_rating` / `letterboxd_vote_count` (`40% Letterboxd / 25% IMDb / 20% Metacritic / 15% TMDB`, catalog priors `LB_P05=2.3 / P90=3.9 / P99=4.3`, `LB_PRIOR_M=2000`, `C=3.32`), expanding `CROWD_SOURCES` to `("imdb", "tmdb", "letterboxd")` (`>=2` crowd sources → `1.00`, else `0.85`). Recalculated all `21,713` films (`20,040` updated, `0` cleared, `+2.32` avg delta) and synced PG↔Qdrant payloads (`21,713/21,713`).
  - Upgraded Trident hybrid ranking (`backend/services/recommendation_service.py`, `backend/services/recommendation_engine.py`): switched RRF to `TRIDENT_RRF_K = 20`, raised Trident's quality floor to `TRIDENT_MIN_QUALITY_SCORE = 62`, lowered Signal A `min_audience_gate` to `G2` (`tmdb>=200 OR imdb>=2000 OR letterboxd>=1500`), added `R2` anti-monopoly (`max 1` film per director and `max 3` pure-auteur items in `Picked For You`), added `R3` deterministic daily anchored rotation (`#1–#3` fixed, `#4–#10` sampled from Top-16), and added `Movie.is_upcoming.is_(False)` to `_MOVIE_QUALITY_GATE`.
- **Trident v3 — Likes + recency (`L2`), soft quality curve + normalized MMR (`M2_soft_sig_k60`), and multi-platform audience gate (December 2026):**
  - Replaced SQL-only Signal C ordering with `RecommendationService._select_signal_c_seeds` (`4.5★` theoretical rating for unrated likes, `+0.25` boost when paired with a numeric rating, `1095d` recency half-life with `0.55` floor).
  - Updated `RecommendationService.hybrid_reranking` (`backend/services/recommendation_service.py`) to apply a soft sigmoid multiplier (`0.65 + 0.35 * sigmoid(vbs)`, `~1.4x` across `VBS 55..90`) and normalize candidate scores to `[0.0, 1.0]` prior to `mmr_rerank`.
  - Replaced Signal A's `min_vote_count: 500` gate with multi-platform `min_audience_gate` (`tmdb >= 500 OR imdb >= 5000 OR letterboxd >= 5000`) backed by new Qdrant payload fields & integer indexes (`imdb_vote_count`, `letterboxd_vote_count`, `letterboxd_rating` synced across all `21,713` Qdrant points after full MDBList backfill: `21,713` synced, `20,031` with Letterboxd scores, expanding the `VBS >= 55` Signal A pool from `4,667` to `9,156` films including `1,366` rescued by Letterboxd votes alone).

### Fixed
- **The security gate had not audited anything for months.** `security_audit.py` ran
  `pip-audit --strict`, whose documented behaviour is to fail the whole audit when dependency
  collection fails — and one package cannot be collected: `torch` installs as `2.10.0+cpu`, a
  PEP 440 local version that does not exist on PyPI. pip-audit aborted there and audited zero
  packages; the wrapper skipped that ERROR line as known torch noise, saw no findings, and
  reported a clean bill of health.

  The same lock file audited without `--strict` reports **84 known vulnerabilities across 18
  packages**, including three HIGH in `cryptography` that GitHub had been flagging for three
  months.

  **Correction to the record: v3.1.0 and v3.1.1 were both tagged claiming "pip-audit clean".
  That claim was false in both.**

  The gate now has to prove it looked: pip-audit always ends with an explicit verdict, so the
  absence of one fails closed. And `torch` is no longer skipped — PyPI carries the same release
  without the local segment, so it is audited by base version in a second pass, which surfaced
  two torch advisories nobody could see.
- CI workflow jobs declared no `permissions`, so `GITHUB_TOKEN` arrived with write scope none of
  them need. One workflow-level `contents: read` block closes all three CodeQL alerts.

---

## [3.1.1] — 2026-09-03

PATCH: dependency maintenance and test coverage only. No API changes.

- **Frontend Dockerfile, Dependabot & CI hermeticity (`feature/infra-ci-hygiene`):**
  - Aligned `frontend/Dockerfile` with `.github/workflows/ci.yml` (`node:24-alpine`, `pnpm@12`, `pnpm install --frozen-lockfile`, key-value `ENV` instructions).
  - Removed obsolete package ignores (`fastapi[all]`, `groq`, `bcrypt`) from `.github/dependabot.yml`.
  - Fixed `test_watchlist_index_route_requires_auth_and_shapes_items` (`backend/tests/test_block3_features.py`) to disable `slowapi`'s Redis limiter during hermetic test execution (`3 passed` with unreachable `REDIS_URL`).

### Added
- Tests for the two dependency surfaces that the suite never touched: the sklearn contract
  used by K-Means cluster selection, and a live Qdrant neighbour search. Both upgrades
  (`scikit-learn` 1.9, `qdrant-client` 1.19) had passed 517 green tests without exercising
  either, and had to be checked by hand.

### Known issues
- The Magic Box era-relaxation safety net has stopped firing: it triggers on
  `results < 8` and the 1950s cyberpunk case now returns exactly 8, all of them padding at
  flat 73-77 scores. Deterministic, unrelated to this release's dependency work, and tracked
  in `BACKLOG.md` — a threshold compared against a *count* switches itself off as the
  catalogue grows.

### Security
- `pnpm audit` is now at **zero** advisories, down from one moderate: the postcss bump closed
  the last one left after the 3.1.0 overrides.

### Changed
- Dependency maintenance, clearing ten Dependabot PRs that had been open since May. Backend:
  `orjson`, `PyJWT`, `pydantic`, `pydantic-settings`, `openai`; `requirements.lock` regenerated
  with hashes and verified by installing it under `--require-hashes`. Frontend: `next` 16.2.11 →
  16.3.4, `react`/`react-dom` 19.2.8, `tailwindcss` 4.3.3, `tailwind-merge` 3.6.0, `postcss`
  8.5.26, `eslint` 9.39.5. Also the `infrastructure-critical` group: `fastapi` 0.136.1 →
  0.141.1, `sqlalchemy` 2.0.51, `alembic` 1.19.0, `scikit-learn` 1.9.0, `qdrant-client`
  1.19.0 and OpenTelemetry 1.44.0 (with the instrumentation packages moved to the matching
  0.65b0 — they are pinned to the SDK version and only move together). Major bumps the
  Dependabot groups exclude (`lucide-react` 1.x, `framer-motion` 13.x) and `@clerk/nextjs`
  were deliberately left out.

---

## [3.1.0] — 2026-09-02

MINOR, not MAJOR: feed rows, filters and mood axes were added, but **no endpoint was removed** —
which is what made 3.0.0 a MAJOR.

- **Frontend Dockerfile, Dependabot & CI hermeticity (`feature/infra-ci-hygiene`):**
  - Aligned `frontend/Dockerfile` with `.github/workflows/ci.yml` (`node:24-alpine`, `pnpm@12`, `pnpm install --frozen-lockfile`, key-value `ENV` instructions).
  - Removed obsolete package ignores (`fastapi[all]`, `groq`, `bcrypt`) from `.github/dependabot.yml`.
  - Fixed `test_watchlist_index_route_requires_auth_and_shapes_items` (`backend/tests/test_block3_features.py`) to disable `slowapi`'s Redis limiter during hermetic test execution (`3 passed` with unreachable `REDIS_URL`).

### Added
- **Source-side provider filtering.** The provider filter moved into each row's own query
  (`EXISTS` over `movie_availability`) instead of being applied after a bounded fetch.
  Post-filtering, `niche` dropped from 20 films to 3 and `random` disappeared entirely.
- **"Leaving Soon" row.** Cross-references `StreamingChange` with what TMDB still confirms, and
  drops films that remain available on another of your services. Head sorted by urgency
  (≤7 days), tail by quality.
- **Watchlist filter, done properly.** Available on the feed and in the Magic Box, via both a
  toggle and phrase detection. The SOURCE toggle switches the whole feed between the catalogue
  and your unwatched watchlist, composing with mood and providers.
- **Mood axes in version control.** `services/mood_axes.py` was declared the single source of
  truth for anchors, thresholds and quadrants while being untracked — so none of its documented
  numbers could be checked against a diff. It is now in git.
- **`docs/AUDIT_PLAYBOOK.md`** — the defect classes this repo actually commits, each with a
  measured instance and how to catch it.
- **`docs/HALLAZGOS_2026-08-19.md`** — why the taste centroid does not beat chance, and the five
  broken instruments that hid it.
- Distributed tracing for Signal B, the Groq call and the vector search. Signals A and C already
  had spans, so a slow search showed a gap with nothing in it.

### Changed
- **Anti-vector: fixed cosine thresholds → decile of the list itself.** The two hardcoded cosines
  demoted between 0 and 22 of 30 candidates depending on the user; one of them never fired at all.
  The rate is now constant by construction, which is a known trade and is documented as one.
- **Groq chain: `qwen3.6-27b` → `qwen3.8-27b`** (decommissioned 14 Sep). `enrich_vectors` no
  longer repeats the model ID — it derives it from `ENRICH_CHAIN`, so `services/llm_models.py`
  is finally the single source it always claimed to be.
- **One version number per deployable.** Three different values were live at once, including a
  hardcoded `V2.1.0_PROD` in the right console and a `"v3.0.0"` sitting inside the i18n message
  files, where it was identical in both languages — data, not a translation.
- Incremental RSS watchlist sync with a count-gated removal reconcile, replacing a full ~20-page
  scrape once per day per user.
- Director pages: case- and accent-insensitive lookup, split cache (public 6h / library never).
- "Random Top Picks" renamed to "Random Picks".

### Changed
- **VBS v3-B (Letterboxd) & Trident v3.1 (`feature/vbs-v3-trident-v31`):**
  - Updated `OMDbClient.calculate_vectorbox_score` and `score_row` (`backend/services/omdb_client.py`, `backend/models/external_schemas.py`) to integrate `letterboxd_rating` / `letterboxd_vote_count` (`40% Letterboxd / 25% IMDb / 20% Metacritic / 15% TMDB`, catalog priors `LB_P05=2.3 / P90=3.9 / P99=4.3`, `LB_PRIOR_M=2000`, `C=3.32`), expanding `CROWD_SOURCES` to `("imdb", "tmdb", "letterboxd")` (`>=2` crowd sources → `1.00`, else `0.85`). Recalculated all `21,713` films (`20,040` updated, `0` cleared, `+2.32` avg delta) and synced PG↔Qdrant payloads (`21,713/21,713`).
  - Upgraded Trident hybrid ranking (`backend/services/recommendation_service.py`, `backend/services/recommendation_engine.py`): switched RRF to `TRIDENT_RRF_K = 20`, raised Trident's quality floor to `TRIDENT_MIN_QUALITY_SCORE = 62`, lowered Signal A `min_audience_gate` to `G2` (`tmdb>=200 OR imdb>=2000 OR letterboxd>=1500`), added `R2` anti-monopoly (`max 1` film per director and `max 3` pure-auteur items in `Picked For You`), added `R3` deterministic daily anchored rotation (`#1–#3` fixed, `#4–#10` sampled from Top-16), and added `Movie.is_upcoming.is_(False)` to `_MOVIE_QUALITY_GATE`.
- **Trident v3 — Likes + recency (`L2`), soft quality curve + normalized MMR (`M2_soft_sig_k60`), and multi-platform audience gate (December 2026):**
  - Replaced SQL-only Signal C ordering with `RecommendationService._select_signal_c_seeds` (`4.5★` theoretical rating for unrated likes, `+0.25` boost when paired with a numeric rating, `1095d` recency half-life with `0.55` floor).
  - Updated `RecommendationService.hybrid_reranking` (`backend/services/recommendation_service.py`) to apply a soft sigmoid multiplier (`0.65 + 0.35 * sigmoid(vbs)`, `~1.4x` across `VBS 55..90`) and normalize candidate scores to `[0.0, 1.0]` prior to `mmr_rerank`.
  - Replaced Signal A's `min_vote_count: 500` gate with multi-platform `min_audience_gate` (`tmdb >= 500 OR imdb >= 5000 OR letterboxd >= 5000`) backed by new Qdrant payload fields & integer indexes (`imdb_vote_count`, `letterboxd_vote_count`, `letterboxd_rating` synced across all `21,713` Qdrant points after full MDBList backfill: `21,713` synced, `20,031` with Letterboxd scores, expanding the `VBS >= 55` Signal A pool from `4,667` to `9,156` films including `1,366` rescued by Letterboxd votes alone).

### Fixed
- **An availability writer that could add and update but never remove.** When a film leaves a
  country, TMDB stops returning that country's block, so the stale row kept asserting the
  provider forever. 47 of the 49 lying rows had been visited by the refresh *after* their own
  row's date — proof it was not a slow queue but an absent deletion. A second layer: `{}` was
  treated as a bad response when it actually means "not available anywhere".
- **`LIMIT` without `ORDER BY`, twice.** In `get_movies_to_refresh` the same hundred films came
  back run after run while others were never refreshed; in `compute_anti_vector`, 50 arbitrary
  negatives were fetched and then 49 of them discarded by the age decay, leaving the user with
  the most data with no anti-vector at all.
- **963 Qdrant points missing ten payload keys** — invisible to every filter, with no error.
  The 2026-07-30 write guard protected new points; it never repaired the old ones.
- **Seven `desc()` on nullable columns without `nullslast()`.** Postgres sorts NULLs first in
  DESC, so "most recently watched" was led by the films with no date at all.
- **Import re-embedded the whole library on every upload.** `enrich_movie` returned `True` on its
  no-change path and the bulk path read that as `needs_vector`: 59 of 59 untouched films asked
  for a new vector, then got re-encoded with the fallback recipe while keeping
  `has_enriched_embedding` set — replacing a Groq-enriched vector with a worse one.
- **The import wizard was unreachable.** Two onboarding guards lived in `AppShell` and the one
  that navigates won, so a fresh sign-up saw the ImportWizard for ~200 ms before being replaced.
  The Letterboxd ZIP had no entry point at all.
- **The similarity rail's vote floor deleted its best neighbours.** `vote_count >= 100` is a fame
  signal, not a quality one, and it removed exactly what the vector got right.
- Autocomplete: poster-less duplicate rows outranked the real film; it now understands directors.
- Streaming provider noise ("X Amazon Channel", "X with Ads") is dropped **at write time** —
  19 of the 55 distinct ES providers, none of them viewable with the base subscription.

### Security
- Nine transitive high-severity advisories closed by raising four overrides in
  `pnpm-workspace.yaml`; two of them already existed with a bound that had gone stale.

---

## [3.0.0] — 2026-07-11

**MAJOR.** Full brutalist "ACID" frontend migration wired to real data end to end, plus a
pre-release audit. MAJOR because public API endpoints were removed alongside the UI overhaul.

---

## Earlier releases

Tags `v2.0.0` through `v2.3.1` predate this file. Use `git log` and `git tag` for their history;
`CUADERNO.md` (the lab notebook) carries the decision record and bug history in full, and
`BACKLOG.md` lists what is still open.

[3.3.0]: https://github.com/braisbrg/VectorBox/compare/v3.2.1...v3.3.0
[3.2.1]: https://github.com/braisbrg/VectorBox/compare/v3.2.0...v3.2.1
[3.2.0]: https://github.com/braisbrg/VectorBox/compare/v3.1.3...v3.2.0
[3.1.3]: https://github.com/braisbrg/VectorBox/compare/v3.1.2...v3.1.3
[3.1.2]: https://github.com/braisbrg/VectorBox/compare/v3.1.1...v3.1.2
[3.1.1]: https://github.com/braisbrg/VectorBox/compare/v3.1.0...v3.1.1
[3.1.0]: https://github.com/braisbrg/VectorBox/compare/v3.0.0...v3.1.0
[3.0.0]: https://github.com/braisbrg/VectorBox/compare/v2.3.1...v3.0.0
