"""
app/totp.py
===========
Verifica in due passaggi (v3.24.0): i codici a 6 cifre delle app di
autenticazione (Google Authenticator, Microsoft Authenticator, Password
di iPhone, 1Password…), cioè lo standard TOTP (RFC 6238).

Perché: l'app è raggiungibile da Internet e una password può essere
indovinata o rubata. Con il secondo passaggio attivo, la sola password
non basta più.

Il calcolo dei codici è scritto qui (una ventina di righe sopra `hmac`,
verificate con i vettori di prova ufficiali della RFC in
tests/test_two_factor.py) invece di aggiungere una dipendenza. L'unica
libreria in più è `segno`, per disegnare il codice QR.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

PERIOD_SECONDS = 30
DIGITS = 6
# Si accetta anche il codice precedente e quello successivo: l'orologio
# del telefono può essere sfasato di qualche secondo, e chi legge il
# codice ci mette un attimo a digitarlo.
WINDOW = 1

RECOVERY_CODES_COUNT = 10


def generate_secret() -> str:
    """Chiave segreta nuova (160 bit, come raccomanda la RFC), in base32: il formato che le app si aspettano."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def _code_at(secret: str, counter: int) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** DIGITS).zfill(DIGITS)


def current_counter(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // PERIOD_SECONDS)


def verify(secret: str, code: str, last_counter: int | None = None, now: float | None = None) -> int | None:
    """
    Se `code` è valido in questo momento ritorna il "contatore" (il
    numero dell'intervallo di 30 secondi) a cui corrisponde, altrimenti
    None. Un codice il cui contatore non supera `last_counter` è
    rifiutato: lo stesso codice non si può usare due volte (chi lo
    avesse sbirciato da dietro le spalle non può riusarlo nei 30-90
    secondi in cui resterebbe valido).
    """
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != DIGITS or not secret:
        return None
    base = current_counter(now)
    for counter in range(base - WINDOW, base + WINDOW + 1):
        if last_counter is not None and counter <= last_counter:
            continue
        try:
            expected = _code_at(secret, counter)
        except (ValueError, TypeError):
            return None
        if hmac.compare_digest(expected, code):
            return counter
    return None


def provisioning_uri(secret: str, username: str, issuer: str) -> str:
    """L'indirizzo `otpauth://` contenuto nel codice QR."""
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={PERIOD_SECONDS}"


def qr_svg(uri: str) -> str:
    """Il codice QR come SVG da inserire direttamente nella pagina (nessun file, nessun servizio esterno: la chiave non lascia mai l'app)."""
    import io

    import segno

    out = io.BytesIO()
    segno.make(uri, error="m").save(out, kind="svg", scale=5, border=2, xmldecl=False, svgns=True, nl=False)
    return out.getvalue().decode("utf-8")


def format_secret(secret: str) -> str:
    """La chiave a gruppi di 4, per chi la deve copiare a mano."""
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


# --- Codici di riserva -------------------------------------------------------
# Per entrare quando il telefono non c'è (perso, rotto, cambiato). Ognuno
# vale una volta sola. Nel database si conserva solo la loro impronta:
# vengono mostrati in chiaro una volta, quando vengono creati.
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # senza caratteri che si confondono (0/o, 1/l/i)


def generate_recovery_codes() -> list[str]:
    def one() -> str:
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        return f"{raw[:5]}-{raw[5:]}"
    return [one() for _ in range(RECOVERY_CODES_COUNT)]


def normalize_recovery_code(code: str) -> str:
    return "".join(ch for ch in (code or "").lower() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    return hashlib.sha256(normalize_recovery_code(code).encode("utf-8")).hexdigest()
