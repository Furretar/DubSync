#!/usr/bin/env bash
# DubSync launcher.  ./run.sh            -> GUI
#                    ./run.sh batch ...  -> headless (see README)
cd "$(dirname "$(readlink -f "$0")")"
args=("$@"); [ ${#args[@]} -eq 0 ] && args=(gui)
export HF_HOME="$PWD/work/hf"
if [ -x "$HOME/.venvs/dubsync/bin/python" ]; then   # agent VM venv
  source tools/env.sh
  exec "$PY" -m dubsync "${args[@]}"
fi
exec nix-shell shell.nix --run "exec python -m dubsync $(printf '%q ' "${args[@]}")"
