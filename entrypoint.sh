#!/bin/sh
# =============================================================================
# entrypoint.sh
# =============================================================================
# Eseguito all'avvio del container. Tabelle mancanti, migrazioni dello
# schema (vedi app/migrations.py) e utente admin di default vengono tutti
# gestiti automaticamente da create_app() al primo import dell'app — vedi
# app/__init__.py — quindi qui non serve alcun passo separato: basta
# avviare gunicorn.
#
# Insieme a gunicorn parte anche il BACKUP AUTOMATICO (v3.20.0): un ciclo
# in sottofondo che una volta al giorno lancia `flask backup`. Sta qui
# dentro, e non in un cron dell'host, perché sull'host di produzione un
# cron non c'è: fino alla v3.19.0 l'unica copia dei dati era quella
# scaricata a mano dalla pagina Backup, cioè di fatto nessuna.
# =============================================================================
set -e

# --- Privilegi ---------------------------------------------------------------
# Al primo giro (da root) lo script qui sotto assegna la cartella dei
# dati all'utente `valigia`, rinuncia ai privilegi e rilancia QUESTO
# file: tutto ciò che segue gira quindi già senza privilegi. Il perché è
# in scripts/drop_privileges.py.
if [ -z "$VALIGIA_PRIVILEGI_GIA_GESTITI" ]; then
    echo "=========================================="
    exec python /app/scripts/drop_privileges.py "$0" "$@"
fi

echo " Valigia — avvio del container"
echo " Ambiente: ${VALIGIA_ENV:-production}"
echo "=========================================="

# --- Backup automatico -------------------------------------------------------
# VALIGIA_BACKUP_OGNI_ORE=0 lo spegne (es. se i backup li fa già l'host).
BACKUP_OGNI_ORE="${VALIGIA_BACKUP_OGNI_ORE:-24}"
BACKUP_CONSERVA="${VALIGIA_BACKUP_CONSERVA:-14}"
BACKUP_DIR="${VALIGIA_DATA_DIR:-/app/data}/backups"

case "$BACKUP_OGNI_ORE" in
    ''|*[!0-9]*) echo "ATTENZIONE: VALIGIA_BACKUP_OGNI_ORE non è un numero, uso 24."; BACKUP_OGNI_ORE=24 ;;
esac

if [ "$BACKUP_OGNI_ORE" -gt 0 ]; then
    echo " Backup automatico: ogni ${BACKUP_OGNI_ORE} ore, conservati gli ultimi ${BACKUP_CONSERVA}"
    (
        # Aspetta che gunicorn abbia finito l'avvio: le migrazioni dello
        # schema le deve fare lui, non due processi insieme.
        sleep 120
        while true; do
            # Si decide guardando l'ETÀ dell'ultimo backup su disco, non
            # contando il tempo da quando è partito il container:
            # altrimenti ogni riavvio azzererebbe il conto (mai un backup
            # su una macchina che si riavvia spesso) oppure ne farebbe
            # uno a ogni riavvio. Mezz'ora di margine perché il controllo
            # gira ogni ora e non deve slittare di un'ora al giorno.
            minuti=$((BACKUP_OGNI_ORE * 60 - 30))
            recente="$(find "$BACKUP_DIR" -name 'valigia-backup-*.zip' -mmin "-${minuti}" 2>/dev/null | head -n 1)"
            if [ -z "$recente" ]; then
                flask --app wsgi backup --conserva "$BACKUP_CONSERVA" \
                    || echo "ATTENZIONE: backup automatico non riuscito (riprovo tra un'ora)."
            fi
            sleep 3600
        done
    ) &
else
    echo " Backup automatico: disattivato (VALIGIA_BACKUP_OGNI_ORE=0)"
fi
echo "=========================================="

exec gunicorn \
    --workers 2 \
    --threads 4 \
    --bind 0.0.0.0:8000 \
    --timeout 60 \
    --access-logfile - \
    --error-logfile - \
    wsgi:app
