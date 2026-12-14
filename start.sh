#!/bin/sh
# Start Sidekick. Usage: ./start.sh            (live; sends from your account if you ran login, else tap-to-send links)
#                        ./start.sh login      (one-time Telegram sign-in)
#                        ./start.sh dryrun     (pretend owner and friend, nothing sent)
cd "$(dirname "$0")" || exit 1
set -a; . ../.env; set +a
unset ANTHROPIC_API_KEY SMOL_CLOUD_TOKEN
case "$1" in
  login)  exec spike/.venv/bin/python host/tg_login.py ;;
  dryrun) exec spike/.venv/bin/python host/dryrun.py "$2" ;;
  gmail)  exec spike/.venv/bin/python host/gmail_client.py login ;;
  eval)   shift; exec spike/.venv/bin/python eval.py "$@" ;;          # before/after score
  learn)  shift; exec spike/.venv/bin/python host/learn.py "$@" ;;    # write lessons.md from traces
  simulate) exec spike/.venv/bin/python host/simulate_owner.py ;;      # scripted owner, for learning data
  *)      exec spike/.venv/bin/python -u host/run_bot.py ;;  # live
esac
