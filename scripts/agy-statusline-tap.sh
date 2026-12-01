#!/bin/sh
# glassbox Antigravity statusline tap
#
# Wraps an existing Antigravity CLI (agy) statusLine command. Records `plan_tier`
# and the `quota` buckets from the statusline stdin JSON (the CLI's only local
# source of either), then hands stdin unchanged to the real command.
# The account key is a sha256 of the login e-mail; the e-mail itself is never written.
#
# Usage (in ~/.gemini/antigravity-cli/settings.json statusLine.command):
#   GLASSBOX_DATA=<dir> sh <path>/agy-statusline-tap.sh <real command> [args...]
#
# Output: $GLASSBOX_DATA/antigravity_quota.jsonl, one line per sample:
#   {"ts":<unix>,"sample":{"s":<conversation_id>,"a":<sha256 of e-mail>,"p":<plan_tier>,
#    "q":{<bucket>:{"remaining_fraction":…,"reset_time":"…"}}}}
# reset_in_seconds is left out (it changes every call); a sample is written only
# when the rest changes, or every 10 min otherwise. An unused bucket (remaining
# fraction 1) moves its reset_time with every call, so that reset_time is not
# compared. Without a sha256 tool nothing is recorded (no account key).
# Recording runs in the background and never blocks or breaks the statusline
# (GLASSBOX_TAP_SYNC=1 runs it in the foreground, for tests). The real command
# gets the same stdin, less a trailing newline.

input=$(cat)

record() {
    em=$(printf '%s' "$input" | jq -r '.email // empty' 2>/dev/null)
    a=""
    if [ -n "$em" ]; then
      if command -v shasum >/dev/null 2>&1; then
        a=$(printf '%s' "$em" | shasum -a 256 | cut -c1-64)
      elif command -v sha256sum >/dev/null 2>&1; then
        a=$(printf '%s' "$em" | sha256sum | cut -c1-64)
      else
        return 0
      fi
    fi
    rl=$(printf '%s' "$input" | jq -c --arg a "$a" '
      if (.quota | type) == "object" or (.plan_tier | type) == "string" then
        {s: .conversation_id, a: $a, p: .plan_tier,
         q: ((if (.quota | type) == "object" then .quota else {} end)
             | with_entries(select(.value | type == "object")
                            | .value |= {remaining_fraction, reset_time}))}
      else empty end' 2>/dev/null)
    [ -n "$rl" ] || return 0
    key=$(printf '%s' "$rl" | jq -c '.q |= with_entries(if .value.remaining_fraction == 1 then .value.reset_time = null else . end)' 2>/dev/null)
    [ -n "$key" ] || return 0
    mkdir -p "$GLASSBOX_DATA" 2>/dev/null || return 0
    last="$GLASSBOX_DATA/.antigravity_quota.last"
    now=$(date +%s)
    if [ -f "$last" ]; then
      read -r last_ts last_key < "$last"
      if [ "$last_key" = "$key" ] && [ $((now - ${last_ts:-0})) -lt 600 ]; then
        return 0
      fi
    fi
    printf '{"ts":%s,"sample":%s}\n' "$now" "$rl" >> "$GLASSBOX_DATA/antigravity_quota.jsonl"
    printf '%s %s\n' "$now" "$key" > "$last"
}

if [ -n "$GLASSBOX_DATA" ] && command -v jq >/dev/null 2>&1; then
  if [ -n "$GLASSBOX_TAP_SYNC" ]; then
    record >/dev/null 2>&1
  else
    ( record ) >/dev/null 2>&1 &
  fi
fi

printf '%s' "$input" | "$@"
