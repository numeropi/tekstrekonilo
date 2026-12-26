#!/bin/bash
# Lanĉilo de Tekstrekonilo (uzas la sisteman Python 3.8, kiu havas tkinter).
DOSIERUJO="$(cd "$(dirname "$0")" && pwd)"
cd "$DOSIERUJO" || exit 1
export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"
exec /usr/bin/python3 "$DOSIERUJO/tekstrekonilo.py" "$@"
