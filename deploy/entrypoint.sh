#!/bin/sh
# Container entrypoint.
# 1. Turns every file in $ATHRBOX_SECRETS_DIR (default /run/secrets) into an upper-case environment variable
#    (github_token -> GITHUB_TOKEN), because the hub reads tokens from the environment
#    (hub.toml names the variable: token_env / password_env). A secret file that cannot be
#    read, or is empty, stops the container; only the file name is printed, never a value.
# 2. With arguments, runs `python -m hub --config <config> <args>` and exits, so that
#    `docker exec athrBOX athrBOX-entrypoint collect all` sees the same environment
#    as the server. `check-secrets` prints which secret variables are set (no values).
#    `publish` runs the publisher loop instead.
# 3. Without arguments: runs `hub collect all` once at start and then every
#    ATHRBOX_COLLECT_INTERVAL seconds in the background (`serve` only receives probe
#    reports), and replaces itself with `hub serve`.
set -eu

SECRETS_DIR="${ATHRBOX_SECRETS_DIR:-/run/secrets}"
# An explicitly configured secrets directory must exist and be traversable: fail closed instead of
# starting without tokens. (The default /run/secrets may be absent, e.g. a bare `docker run`.)
if [ -n "${ATHRBOX_SECRETS_DIR:-}" ] && { [ ! -d "$SECRETS_DIR" ] || [ ! -x "$SECRETS_DIR" ] || [ ! -r "$SECRETS_DIR" ]; }; then
  echo "secrets directory missing or not readable/traversable by uid $(id -u): $SECRETS_DIR" >&2
  exit 1
fi
if [ -d "$SECRETS_DIR" ]; then
  for f in "$SECRETS_DIR"/*; do
    [ -f "$f" ] || continue
    base=$(basename "$f")
    name=$(printf '%s' "$base" | tr 'a-z-' 'A-Z_')
    if ! val=$(cat "$f" 2>/dev/null); then
      echo "cannot read secret file: $base (owner/mode must let uid $(id -u) read it)" >&2
      exit 1
    fi
    if [ -z "$val" ]; then
      echo "secret file is empty: $base" >&2
      exit 1
    fi
    export "$name=$val"
    SECRET_NAMES="${SECRET_NAMES:-} $name"
  done
fi

if [ -n "${ATHRBOX_SECRETS_DIR:-}" ] && [ -z "${SECRET_NAMES:-}" ]; then
  echo "no readable non-empty secret file in $SECRETS_DIR" >&2
  exit 1
fi

# `publish` (the publisher service): write the config given as variables to files, then loop.
if [ "${1:-}" = "publish" ]; then
  d="${ATHRBOX_PUBLISH_DIR:?set ATHRBOX_PUBLISH_DIR}"
  put() { [ -z "$2" ] || printf '%s\n' "$2" > "$d/$1"; }
  umask 077
  mkdir -p "$d"
  put public.toml "${ATHRBOX_PUBLIC_TOML:-}"
  put terms.json "${ATHRBOX_TERMS_JSON:-}"
  put ping_publish "${ATHRBOX_PING_PUBLISH:-}"
  put ping_probes "${ATHRBOX_PING_PROBES:-}"
  shift
  [ $# -gt 0 ] || set -- --loop
  exec python -m hub.publish "$@"
fi

# Hub config: the file in ATHRBOX_CONFIG, or one generated from ATHRBOX_DOMAIN and friends.
CONFIG="${ATHRBOX_CONFIG:-}"
if [ -z "$CONFIG" ] && [ -n "${ATHRBOX_DOMAIN:-}" ]; then
  case "$ATHRBOX_DOMAIN" in
    *[!A-Za-z0-9.-]*) echo "ATHRBOX_DOMAIN must be a bare host name (no scheme, port or path)" >&2; exit 1 ;;
  esac
  zone="${ATHRBOX_TZ:-Asia/Dhaka}"
  case "$zone" in
    *[!A-Za-z0-9_/+-]*) echo "ATHRBOX_TZ must be a time zone name" >&2; exit 1 ;;
  esac
  # [beszel] from its own variables; [beszel.map] stays in ATHRBOX_HUB_TOML (TOML allows either order)
  beszel=""
  if [ -n "${BESZEL_URL:-}" ]; then
    if printf '%s\n' "${ATHRBOX_HUB_TOML:-}" | grep -Eq '^[[:space:]]*\[[[:space:]]*("beszel"|'\''beszel'\''|beszel)[[:space:]]*\][[:space:]]*(#.*)?$'; then
      echo "remove the [beszel] table from ATHRBOX_HUB_TOML: BESZEL_URL / BESZEL_USER now provide it (keep [beszel.map])" >&2
      exit 1
    fi
    for v in "$BESZEL_URL" "${BESZEL_USER:-}"; do
      case "$v" in
        ''|*[!A-Za-z0-9.:/@_+-]*) echo "BESZEL_URL needs BESZEL_USER; both: letters, digits and . : / @ _ + - only" >&2; exit 1 ;;
      esac
    done
    beszel=$(printf '[beszel]\nurl = "%s"\nuser = "%s"\npassword_env = "BESZEL_PASSWORD"' "$BESZEL_URL" "$BESZEL_USER")
  fi
  CONFIG="${TMPDIR:-/tmp}/hub.toml"
  # written aside and renamed: `docker exec` runs this again while the server is up
  cat > "$CONFIG.$$" <<EOF
db = "/data/hub.sqlite"
host = "0.0.0.0"
port = 8787
tz = "$zone"
${ATHRBOX_HUB_TOML:-}
$beszel
[serve]
hosts = ["$ATHRBOX_DOMAIN", "athrBOX"]
EOF
  mv "$CONFIG.$$" "$CONFIG"
fi
CONFIG="${CONFIG:-/etc/athrBOX/hub.toml}"

if [ "${1:-}" = "check-secrets" ]; then
  for n in ${SECRET_NAMES:-}; do echo "$n: set"; done
  exit 0
fi

if [ $# -gt 0 ]; then
  exec python -m hub --config "$CONFIG" "$@"
fi

INTERVAL="${ATHRBOX_COLLECT_INTERVAL:-300}"
case "$INTERVAL" in
  ''|*[!0-9]*) echo "ATHRBOX_COLLECT_INTERVAL must be a number of seconds" >&2; exit 1 ;;
esac

(
  while true; do
    python -m hub --config "$CONFIG" collect all || echo "collect failed" >&2
    sleep "$INTERVAL"
  done
) &

exec python -m hub --config "$CONFIG" serve
