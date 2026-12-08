"""
scripts/drop_privileges.py
==========================
Usato SOLO da entrypoint.sh, dentro il container (v3.22.0).

Fino alla v3.21.0 l'app girava nel container come root: chi avesse
trovato una falla nell'app (es. un caricamento di file gestito male)
avrebbe avuto i permessi massimi lì dentro — poter riscrivere il codice
dell'app compreso. Ora gira come utente `valigia`, che può scrivere solo
nella cartella dei dati.

Perché non basta `USER valigia` nel Dockerfile: la cartella dei dati è
montata dall'host e contiene file creati finora da root. Serve un
passaggio, ancora da root, che li assegni al nuovo utente; poi si
rinuncia ai privilegi e si riavvia entrypoint.sh, che da lì prosegue
normalmente (backup automatico e gunicorn partono già senza privilegi).

Regola: questo script non deve MAI impedire all'app di partire. Se i
privilegi non si possono ridurre (cartella dati che l'utente non riesce
a scrivere, es. un disco di rete con permessi propri) lo scrive nel log
e si prosegue come root, come prima di questa versione.
"""

import os
import pwd
import sys

USER = "valigia"
ALREADY_DONE_FLAG = "VALIGIA_PRIVILEGI_GIA_GESTITI"


def _log(message: str) -> None:
    print(f" {message}", flush=True)


def _chown_tree(root: str, uid: int, gid: int) -> None:
    """Assegna all'utente tutto ciò che sta nella cartella dati e non è già suo."""
    paths = [root]
    for folder, dirnames, filenames in os.walk(root):
        paths.extend(os.path.join(folder, name) for name in dirnames + filenames)
    for path in paths:
        try:
            st = os.lstat(path)
            if st.st_uid != uid or st.st_gid != gid:
                os.lchown(path, uid, gid)
        except OSError:
            pass  # si verifica sotto, provando davvero a scrivere


def _can_write_as(uid: int, gid: int, data_dir: str) -> bool:
    """Prova DAVVERO, in un processo figlio con i privilegi ridotti, a scrivere nella cartella dati e ad aprire i file che contiene."""
    pid = os.fork()
    if pid == 0:
        try:
            os.setgroups([gid])
            os.setgid(gid)
            os.setuid(uid)
            probe = os.path.join(data_dir, ".prova-scrittura")
            with open(probe, "w") as fh:
                fh.write("ok")
            os.unlink(probe)
            # Ogni file che l'app usa direttamente: il database (in
            # scrittura) e gli altri, es. la chiave segreta `.secret_key`
            # (se non fosse leggibile l'app ne genererebbe un'altra,
            # scollegando tutti).
            for name in os.listdir(data_dir):
                path = os.path.join(data_dir, name)
                if os.path.isfile(path):
                    with open(path, "r+b" if name.endswith((".db", ".db-wal", ".db-shm")) else "rb"):
                        pass
            os._exit(0)
        except BaseException:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    return os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0


def main() -> None:
    command = sys.argv[1:]
    if not command:
        sys.exit("drop_privileges.py: manca il comando da eseguire")
    os.environ[ALREADY_DONE_FLAG] = "1"

    if os.getuid() != 0:
        os.execvp(command[0], command)  # già senza privilegi (es. `docker run --user`)

    if os.environ.get("VALIGIA_RESTA_ROOT", "").strip().lower() in ("1", "true", "si", "sì"):
        _log("Utente: root (VALIGIA_RESTA_ROOT attivo)")
        os.execvp(command[0], command)

    data_dir = os.environ.get("VALIGIA_DATA_DIR", "/app/data")
    try:
        user = pwd.getpwnam(USER)
    except KeyError:
        _log(f"ATTENZIONE: l'utente '{USER}' non esiste in questa immagine, proseguo come root.")
        os.execvp(command[0], command)

    os.makedirs(data_dir, exist_ok=True)
    _chown_tree(data_dir, user.pw_uid, user.pw_gid)

    if not _can_write_as(user.pw_uid, user.pw_gid, data_dir):
        _log(f"ATTENZIONE: l'utente '{USER}' non riesce a scrivere in {data_dir}: proseguo come root.")
        os.execvp(command[0], command)

    os.setgroups([user.pw_gid])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    os.environ["HOME"] = data_dir
    os.environ["USER"] = os.environ["LOGNAME"] = USER
    _log(f"Utente: {USER} (privilegi ridotti)")
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
