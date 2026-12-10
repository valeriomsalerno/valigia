"""
app/photo_fetch.py
==================
Foto degli oggetti da internet (v3.28.0): ricerca e scaricamento.

Prima l'unico modo per dare una foto a un oggetto era scaricarla sul
telefono o sul computer e poi caricarla. Ora la si cerca dalla pagina
dell'oggetto e il SERVER la scarica e la conserva in data/item-photos,
come una foto caricata: da lì in poi non dipende più dal sito d'origine.

Due cose da sapere:

1. La ricerca usa servizi gratuiti senza registrazione (Openverse e
   Wikimedia Commons): ottimi per oggetti comuni, poveri per un prodotto
   preciso ("Rimowa Classic Cabin"). Se nel file .env c'è
   VALIGIA_BRAVE_API_KEY, si interroga per prima anche la ricerca
   immagini di Brave, che trova le foto dei prodotti. Per tutto il resto
   la pagina offre "Incolla la foto copiata" (da Google Immagini o da
   qualunque sito) e "Incolla un indirizzo". Openverse e Commons parlano
   inglese: la ricerca viene prima tradotta (translate_to_english).

2. Scaricare un indirizzo scritto da un utente, dal server, è un rischio
   noto (SSRF): un indirizzo come http://192.168.1.1/ farebbe parlare il
   server con la rete di casa. Per questo download_image accetta solo
   http/https sulle porte standard, verifica che OGNI indirizzo IP del
   sito sia pubblico, si collega proprio a quell'IP (un secondo DNS non
   può dirottarlo altrove), ricontrolla ogni reindirizzamento, si ferma
   a 10 MB e accetta solo file che Pillow riconosce come immagini.
"""

from __future__ import annotations

import functools
import html
import http.client
import io
import ipaddress
import json
import socket
import ssl
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_JSON_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 10
MAX_REDIRECTS = 4
MAX_RESULTS = 30
USER_AGENT = "Valigia/3 (app personale self-hosted per preparare le valigie)"


class PhotoFetchError(Exception):
    """Un problema da mostrare all'utente così com'è (messaggio in italiano)."""


# ---------------------------------------------------------------------------
# Collegamento sicuro
# ---------------------------------------------------------------------------
def _public_ip_for(host: str, port: int) -> str:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise PhotoFetchError("Il sito della foto non esiste o non risponde.") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses:
        raise PhotoFetchError("Il sito della foto non esiste o non risponde.")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if not ip.is_global or ip.is_multicast:
            raise PhotoFetchError("Indirizzo non permesso: le foto si scaricano solo da siti pubblici.")
    return sorted(addresses)[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, ip, **kwargs):
        super().__init__(host, **kwargs)
        self._pinned_ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, ip, **kwargs):
        super().__init__(host, context=ssl.create_default_context(), **kwargs)
        self._pinned_ip = ip

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _get(url: str, max_bytes: int, accept: str, headers: dict | None = None) -> tuple[bytes, str]:
    """GET con tutte le verifiche descritte in cima al file. Ritorna (corpo, content-type)."""
    for _ in range(MAX_REDIRECTS + 1):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise PhotoFetchError("Serve un indirizzo che inizi con http:// o https://.")
        if parts.username or parts.password:
            raise PhotoFetchError("Indirizzo non permesso.")
        default_port = 443 if parts.scheme == "https" else 80
        port = parts.port or default_port
        if port != default_port:
            raise PhotoFetchError("Indirizzo non permesso: porta insolita.")

        ip = _public_ip_for(parts.hostname, port)
        cls = _PinnedHTTPSConnection if parts.scheme == "https" else _PinnedHTTPConnection
        conn = cls(parts.hostname, ip, port=port, timeout=TIMEOUT_SECONDS)
        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        try:
            conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept": accept, **(headers or {})})
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    raise PhotoFetchError("Il sito della foto ha risposto in modo strano.")
                url = urllib.parse.urljoin(url, location)
                continue
            if response.status != 200:
                raise PhotoFetchError(f"Il sito della foto ha risposto con un errore ({response.status}).")
            length = response.getheader("Content-Length")
            if length and length.isdigit() and int(length) > max_bytes:
                raise PhotoFetchError("Foto troppo grande (massimo 10 MB).")
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise PhotoFetchError("Foto troppo grande (massimo 10 MB).")
            return body, (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
        except (OSError, http.client.HTTPException) as exc:
            raise PhotoFetchError("Il sito della foto non risponde. Riprova o scegline un'altra.") from exc
        finally:
            conn.close()
    raise PhotoFetchError("Troppi reindirizzamenti: scegli un'altra foto.")


# ---------------------------------------------------------------------------
# Scaricamento di una foto
# ---------------------------------------------------------------------------
_KEEP_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}


def normalise_image(data: bytes) -> tuple[bytes, str]:
    """
    Verifica che `data` sia davvero un'immagine e la restituisce in un
    formato che l'app sa già servire e ridurre (jpg/png/webp): GIF, AVIF,
    BMP e simili vengono convertiti, i formati già giusti restano intatti.
    """
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as image:
            fmt = image.format or ""
            if fmt in _KEEP_FORMATS:
                return data, _KEEP_FORMATS[fmt]
            image.seek(0)
            has_alpha = image.mode in ("RGBA", "LA", "P")
            converted = image.convert("RGBA" if has_alpha else "RGB")
            out = io.BytesIO()
            if has_alpha:
                converted.save(out, "PNG", optimize=True)
                return out.getvalue(), "png"
            converted.save(out, "JPEG", quality=88)
            return out.getvalue(), "jpg"
    except PhotoFetchError:
        raise
    except Exception as exc:  # Pillow solleva eccezioni diverse a seconda del formato
        raise PhotoFetchError("Quell'indirizzo non porta a una foto (forse è la pagina che la contiene).") from exc


def download_image(url: str) -> tuple[bytes, str]:
    """Scarica la foto all'indirizzo `url` e la restituisce come (byte, estensione)."""
    url = (url or "").strip()
    if not url:
        raise PhotoFetchError("Manca l'indirizzo della foto.")
    body, _content_type = _get(url, MAX_IMAGE_BYTES, "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8")
    return normalise_image(body)


# ---------------------------------------------------------------------------
# Ricerca
# ---------------------------------------------------------------------------
def _get_json(url: str, headers: dict | None = None) -> dict:
    body, _ = _get(url, MAX_JSON_BYTES, "application/json", headers)
    return json.loads(body.decode("utf-8"))


def _search_openverse(query: str) -> list[dict]:
    data = _get_json("https://api.openverse.org/v1/images/?" + urllib.parse.urlencode(
        {"q": query, "page_size": 20, "mature": "false"}))
    results = []
    for r in data.get("results", []):
        if r.get("url") and r.get("thumbnail"):
            results.append({"anteprima": r["thumbnail"], "indirizzo": r["url"],
                            "titolo": r.get("title") or "", "fonte": "Openverse"})
    return results


def _search_commons(query: str) -> list[dict]:
    data = _get_json("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrsearch": f"{query} filetype:bitmap|drawing", "gsrlimit": 20,
        "prop": "imageinfo", "iiprop": "url|mime|size", "iiurlwidth": 400,
    }))
    pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    results = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        thumb = info.get("thumburl")
        if not thumb or info.get("mime") not in ("image/jpeg", "image/png", "image/webp", "image/svg+xml"):
            continue
        if info.get("mime") != "image/svg+xml" and (info.get("width") or 0) <= 1600:
            full = info.get("url")
        else:  # troppo grande, o un disegno vettoriale: la versione larga 1200 px
            full = thumb.replace("/400px-", "/1200px-")
        results.append({"anteprima": thumb, "indirizzo": full,
                        "titolo": page.get("title", "").removeprefix("File:"), "fonte": "Wikimedia Commons"})
    return results


def _search_brave(query: str, api_key: str) -> list[dict]:
    data = _get_json(
        "https://api.search.brave.com/res/v1/images/search?" + urllib.parse.urlencode(
            {"q": query, "count": 20, "safesearch": "strict"}),
        headers={"X-Subscription-Token": api_key},
    )
    results = []
    for r in data.get("results", []):
        full = (r.get("properties") or {}).get("url")
        thumb = (r.get("thumbnail") or {}).get("src")
        if full and thumb:
            results.append({"anteprima": thumb, "indirizzo": full,
                            "titolo": r.get("title") or "", "fonte": r.get("source") or "Brave"})
    return results


@functools.lru_cache(maxsize=256)
def translate_to_english(query: str) -> str:
    """
    Traduce in inglese il nome di un oggetto per Openverse e Commons.

    Perché (v3.28.1): i due servizi gratuiti descrivono le foto quasi solo
    in inglese. "calze di spugna" trovava ZERO foto, "terry socks" ne
    trova una trentina. Usa MyMemory (gratuito, senza registrazione, alcune
    migliaia di caratteri al giorno: più che abbastanza per qualche nome di
    oggetto). Se non risponde o ha finito la quota, si cerca con le parole
    originali: la ricerca va avanti comunque, solo più povera.
    """
    try:
        data = _get_json("https://api.mymemory.translated.net/get?" + urllib.parse.urlencode(
            {"q": query, "langpair": "it|en"}))
    except Exception:
        return query
    text = html.unescape(((data.get("responseData") or {}).get("translatedText") or "")).strip().rstrip(".")
    # A quota finita MyMemory mette un avviso ("MYMEMORY WARNING: ...") al
    # posto della traduzione: meglio la parola originale.
    if (str(data.get("responseStatus")) != "200" or not text
            or "MYMEMORY" in text.upper() or len(text) > 3 * len(query) + 20):
        return query
    return text


def _free_queries(query: str) -> list[str]:
    """
    Le ricerche da tentare sui servizi gratuiti, dalla più precisa alla
    più generica: la traduzione ("terry socks"), le parole originali, poi
    in inglese il nome principale, che è l'ultima parola ("socks"); senza
    traduzione, la prima parola italiana.
    """
    english = translate_to_english(query)
    # L'originale subito dopo la traduzione: un nome di marca ("Rimowa
    # Classic Cabin") si trova così com'è, mentre ridotto all'ultima parola
    # della traduzione ("case") porterebbe foto di tutt'altro.
    attempts = [english, query]
    translated = english.casefold() != query.casefold()
    words = (english if translated else query).split()
    if len(words) > 1:
        # In inglese il nome principale è in fondo ("terry socks" -> "socks"),
        # in italiano in testa ("calze di spugna" -> "calze").
        attempts.append(words[-1] if translated else words[0])
    seen, unique = set(), []
    for a in attempts:
        if a.casefold() not in seen:
            seen.add(a.casefold())
            unique.append(a)
    return unique


def _search_free(search, attempts: list[str]) -> list[dict]:
    """Prova le ricerche di _free_queries finché il servizio trova qualcosa."""
    for attempt in attempts:
        results = search(attempt)
        if results:
            return results
    return []


def search_images(query: str, brave_api_key: str | None = None) -> dict:
    """
    Interroga in parallelo i servizi disponibili. Ritorna
    {"risultati": [...], "errori": [...]}: un servizio che non risponde
    non blocca gli altri, e il suo nome finisce tra gli errori.
    """
    query = (query or "").strip()[:100]
    if not query:
        return {"risultati": [], "errori": []}
    providers = []
    if brave_api_key:  # Brave capisce l'italiano: riceve la ricerca così com'è
        providers.append(("Brave", lambda: _search_brave(query, brave_api_key)))
    # Tradotta una volta sola, prima di partire: dentro i due servizi in
    # parallelo sarebbero due richieste uguali a MyMemory.
    attempts = _free_queries(query)
    providers += [("Wikimedia Commons", lambda: _search_free(_search_commons, attempts)),
                  ("Openverse", lambda: _search_free(_search_openverse, attempts))]

    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        futures = [(name, pool.submit(fn)) for name, fn in providers]
    lists, errors = [], []
    for name, future in futures:
        try:
            lists.append(future.result())
        except Exception:
            errors.append(name)
            lists.append([])

    # Brave per primo (risultati da prodotto), poi gli altri alternati.
    results = list(lists[0]) if brave_api_key else []
    rest = lists[1:] if brave_api_key else lists
    for i in range(max((len(x) for x in rest), default=0)):
        for x in rest:
            if i < len(x):
                results.append(x[i])
    seen, unique = set(), []
    for r in results:
        if r["indirizzo"] not in seen:
            seen.add(r["indirizzo"])
            unique.append(r)
    return {"risultati": unique[:MAX_RESULTS], "errori": errors}
