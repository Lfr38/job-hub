#!/bin/bash
# Wrapper minimalista: attiva il venv, carica i segreti, lancia l'orchestratore unico.
#
# Tutta la logica vive in run_pipeline.py: qui non si sceglie nessuna fonte e non si
# orchestra niente, altrimenti tornano i tre orchestratori divergenti del passato
# (questo script, run_pipeline.py e il pulsante della dashboard dicevano cose diverse
# sullo stesso progetto e con fonti diverse).
#
# Uso:  ./scripts/run_full_pipeline.sh               pipeline completa
#       ./scripts/run_full_pipeline.sh --only ai     solo valutazione AI
set -e

cd "$(dirname "$0")/.."
source venv/bin/activate

# Segreti (password SMTP, chiavi API): .env non è in git
if [ -f .env ]; then
    set -a
    source .env
    set +a
fi

echo "🤖 Job Pipeline — $(date '+%d/%m/%Y %H:%M')"
exec python run_pipeline.py "$@"
