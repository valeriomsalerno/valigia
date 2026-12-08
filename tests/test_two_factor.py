"""
tests/test_two_factor.py
========================
Verifica in due passaggi (v3.24.0, vedi app/totp.py e auth/routes.py).
"""

import base64
import re
import time

from app import totp
from app.extensions import db
from app.models import User
from tests.test_v3_19 import ADMIN_PASSWORD, app, _login_admin, _make_user  # noqa: F401 (app è la fixture)


def _code(secret, offset=0):
    return totp._code_at(secret, totp.current_counter() + offset)


def _enable_for_admin(client):
    """Attiva la verifica passando dalla pagina vera; ritorna (chiave, codici di riserva)."""
    client.post("/account/due-passaggi", data={"action": "prepara", "password": ADMIN_PASSWORD})
    with client.session_transaction() as sess:
        secret = sess["2fa_setup_secret"]
    resp = client.post(
        "/account/due-passaggi", data={"action": "attiva", "password": ADMIN_PASSWORD, "code": _code(secret)},
    )
    html = resp.data.decode("utf-8")
    codes = re.findall(r"\b[a-z2-9]{5}-[a-z2-9]{5}\b", html.split("data-recovery-codes")[1].split("</pre>")[0])
    return secret, codes


def _password_step(app, username="admin", password=ADMIN_PASSWORD):
    client = app.test_client()
    resp = client.post("/login", data={"username": username, "password": password})
    return client, resp


def test_i_codici_coincidono_con_i_vettori_ufficiali_della_rfc_6238():
    secret = base64.b32encode(b"12345678901234567890").decode()
    # Appendice B della RFC (SHA-1), ultime 6 cifre dei codici a 8.
    for seconds, expected in [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")]:
        assert totp._code_at(secret, seconds // 30) == expected
        assert totp.verify(secret, expected, now=seconds) == seconds // 30
    assert totp.verify(secret, "287082", now=59 + 30) is not None    # il codice precedente vale ancora
    assert totp.verify(secret, "287082", now=59 + 90) is None        # ma non per sempre
    assert totp.verify(secret, "287082", last_counter=1, now=59) is None  # e mai due volte
    assert totp.verify(secret, "abc", now=59) is None and totp.verify("non-base32!", "123456") is None


def test_attivazione_e_accesso_con_il_codice(app):
    client = app.test_client()
    _login_admin(client)

    # Senza password la pagina non fa nulla.
    client.post("/account/due-passaggi", data={"action": "prepara", "password": "sbagliata"})
    with client.session_transaction() as sess:
        assert "2fa_setup_secret" not in sess

    html = client.post("/account/due-passaggi", data={"action": "prepara", "password": ADMIN_PASSWORD}).data.decode("utf-8")
    assert "<svg" in html
    with client.session_transaction() as sess:
        secret = sess["2fa_setup_secret"]
    assert totp.format_secret(secret) in html
    with app.app_context():
        assert User.query.first().totp_enabled is False   # non ancora: manca la conferma

    # Un codice sbagliato non attiva niente.
    client.post("/account/due-passaggi", data={"action": "attiva", "password": ADMIN_PASSWORD, "code": "000000"})
    with app.app_context():
        assert User.query.first().totp_enabled is False

    secret, codes = _enable_for_admin(client)
    assert len(codes) == 10 and len(set(codes)) == 10
    with app.app_context():
        admin = User.query.first()
        assert admin.totp_enabled and admin.totp_secret == secret and admin.recovery_codes_left == 10
        assert codes[0] not in (admin.totp_recovery_hashes or "")   # nel database solo le impronte
    # I codici di riserva non si rivedono più.
    assert codes[0] not in client.get("/account/due-passaggi").data.decode("utf-8")

    # Nuovo accesso: la password da sola non basta.
    client2, resp = _password_step(app)
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/login/codice")
    assert client2.get("/viaggi/").status_code == 302          # ancora fuori
    assert client2.get("/api/csrf-token").status_code == 401

    assert "Codice non corretto" in client2.post("/login/codice", data={"code": "000000"}).data.decode("utf-8")
    assert client2.get("/viaggi/").status_code == 302

    resp = client2.post("/login/codice", data={"code": _code(secret, offset=1)})
    assert resp.status_code == 302 and "/login" not in resp.headers["Location"]
    assert client2.get("/viaggi/").status_code == 200


def test_lo_stesso_codice_non_vale_due_volte(app):
    client = app.test_client()
    _login_admin(client)
    secret, _ = _enable_for_admin(client)
    code = _code(secret, offset=1)

    first, _ = _password_step(app)
    assert first.post("/login/codice", data={"code": code}).status_code == 302
    assert first.get("/viaggi/").status_code == 200

    second, _ = _password_step(app)
    assert "Codice non corretto" in second.post("/login/codice", data={"code": code}).data.decode("utf-8")
    assert second.get("/viaggi/").status_code == 302


def test_codice_di_riserva_una_volta_sola(app):
    client = app.test_client()
    _login_admin(client)
    _, codes = _enable_for_admin(client)

    first, _ = _password_step(app)
    resp = first.post("/login/codice", data={"code": codes[3].upper().replace("-", " ")}, follow_redirects=True)
    assert "te ne restano 9" in resp.data.decode("utf-8")
    assert first.get("/viaggi/").status_code == 200

    second, _ = _password_step(app)
    assert "Codice non corretto" in second.post("/login/codice", data={"code": codes[3]}).data.decode("utf-8")


def test_i_codici_sbagliati_fanno_scattare_il_blocco(app):
    client = app.test_client()
    _login_admin(client)
    secret, _ = _enable_for_admin(client)

    attacker, _ = _password_step(app)   # conosce la password, non ha il telefono
    for _ in range(User.LOGIN_MAX_FAILURES):
        attacker.post("/login/codice", data={"code": "000000"})
    # Da qui nemmeno il codice giusto passa, finché dura il blocco.
    resp = attacker.post("/login/codice", data={"code": _code(secret, offset=1)})
    assert "Troppi tentativi" in resp.data.decode("utf-8")
    assert attacker.get("/viaggi/").status_code == 302


def test_il_secondo_passaggio_scade_e_non_si_raggiunge_senza_password(app):
    client = app.test_client()
    _login_admin(client)
    secret, _ = _enable_for_admin(client)

    # Senza essere passati dalla password: si torna all'accesso.
    assert app.test_client().get("/login/codice").headers["Location"].endswith("/login")
    assert app.test_client().post("/login/codice", data={"code": _code(secret)}).headers["Location"].endswith("/login")

    late, _ = _password_step(app)
    with late.session_transaction() as sess:
        sess["2fa_started"] = int(time.time()) - 11 * 60
    resp = late.post("/login/codice", data={"code": _code(secret, offset=1)})
    assert resp.headers["Location"].endswith("/login")
    assert late.get("/viaggi/").status_code == 302


def test_rigenerare_e_disattivare_richiedono_la_password(app):
    client = app.test_client()
    _login_admin(client)
    _, old_codes = _enable_for_admin(client)

    client.post("/account/due-passaggi", data={"action": "disattiva", "password": "sbagliata"})
    with app.app_context():
        assert User.query.first().totp_enabled is True

    html = client.post("/account/due-passaggi", data={"action": "rigenera", "password": ADMIN_PASSWORD}).data.decode("utf-8")
    new_codes = re.findall(r"\b[a-z2-9]{5}-[a-z2-9]{5}\b", html.split("data-recovery-codes")[1].split("</pre>")[0])
    assert len(new_codes) == 10 and not set(new_codes) & set(old_codes)
    fresh, _ = _password_step(app)
    assert "Codice non corretto" in fresh.post("/login/codice", data={"code": old_codes[0]}).data.decode("utf-8")

    client.post("/account/due-passaggi", data={"action": "disattiva", "password": ADMIN_PASSWORD})
    with app.app_context():
        admin = User.query.first()
        assert not admin.totp_enabled and admin.totp_secret is None and admin.totp_recovery_hashes is None
    again, resp = _password_step(app)
    assert again.get("/viaggi/").status_code == 200   # di nuovo solo password


def test_chi_non_la_attiva_entra_come_prima(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        _make_user("semplice")
    other = app.test_client()
    resp = other.post("/login", data={"username": "semplice", "password": "password123"})
    assert resp.status_code == 302 and "/login" not in resp.headers["Location"]
    assert other.get("/viaggi/").status_code == 200


def test_telefono_perso_l_amministratore_o_il_comando_la_spengono(app):
    client = app.test_client()
    _login_admin(client)
    with app.app_context():
        uid = _make_user("smarrito")
        user = db.session.get(User, uid)
        user.enable_two_factor(totp.generate_secret(), 0)
        db.session.commit()

    assert client.get("/utenti/").data.decode("utf-8").count("Due passaggi") == 1
    client.post(f"/utenti/{uid}/disattiva-due-passaggi")
    with app.app_context():
        assert db.session.get(User, uid).totp_enabled is False

    # Il comando di emergenza per l'amministratore rimasto fuori.
    _enable_for_admin(client)
    result = app.test_cli_runner().invoke(args=["reset-admin-password", "nuovaPassword99"])
    assert "disattivata" in result.output
    with app.app_context():
        assert User.query.filter_by(username="admin").first().totp_enabled is False

    with app.app_context():
        user = db.session.get(User, uid)
        user.enable_two_factor(totp.generate_secret(), 0)
        db.session.commit()
    result = app.test_cli_runner().invoke(args=["disattiva-due-passaggi", "smarrito"])
    assert result.exit_code == 0
    with app.app_context():
        assert db.session.get(User, uid).totp_enabled is False


def test_un_utente_normale_non_puo_spegnerla_a_un_altro(app):
    client = app.test_client()
    _login_admin(client)
    _enable_for_admin(client)
    with app.app_context():
        _make_user("curioso")
        admin_id = User.query.filter_by(username="admin").first().id
    other = app.test_client()
    other.post("/login", data={"username": "curioso", "password": "password123"})
    assert other.post(f"/utenti/{admin_id}/disattiva-due-passaggi").status_code in (302, 403)
    with app.app_context():
        assert db.session.get(User, admin_id).totp_enabled is True
