"""
Eseguito DENTRO il container dal lavoro "docker" di GitHub Actions
(.github/workflows/test.yml): verifica che ogni processo dell'app
(gunicorn, i suoi worker, il ciclo del backup automatico) giri come
utente `valigia` e non come root. Si saltano i processi avviati da
`docker exec` (hanno PPid 0 e non sono il processo 1): sono questo
stesso controllo, non l'app.
"""
import os
import sys

EXPECTED_UID = "10001"
wrong = []
for pid in sorted((p for p in os.listdir("/proc") if p.isdigit()), key=int):
    try:
        with open(f"/proc/{pid}/status") as fh:
            status = dict(line.rstrip("\n").split(":\t", 1) for line in fh if ":\t" in line)
    except OSError:
        continue
    if pid != "1" and status["PPid"] == "0":
        continue
    uid = status["Uid"].split()[0]
    print(f"pid {pid:>4}  uid {uid:>5}  {status['Name']}")
    if uid != EXPECTED_UID:
        wrong.append(pid)

sys.exit(f"processi con privilegi sbagliati: {wrong}" if wrong else 0)
