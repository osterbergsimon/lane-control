#!/bin/sh
# persona-hook.sh: Claude Code SessionStart hook (matchers startup|resume|clear|compact) that gives a lane-control
# session its persona back at start, on resume, after /clear and after every compaction. What it prints becomes the
# session's context.
#
# It prints $LANE_PERSONA only when LANE_ROLE and LANE_PERSONA are both set. LANE_PERSONA is one file or several
# joined by ':' (the shared persona in the installed tree, then the project's settings.md and its own files), each
# read in place at every start, so an update is seen at the next one; a file that is missing or unreadable is skipped,
# and when that is the first (the persona itself) the output starts with one line telling the session to stop and run
# lane-control doctor.
# The env vars are the marker: a worker started in the same checkout does not have them, so it never gets this persona
# (core/reliability.md 11). It never fails the session and always exits 0.
#
# Claude keeps at most 10,000 characters of a hook's output. A longer persona is not cut silently: the hook prints
# a first line telling the session to read the files now, then as much of them as fits, cut at a line end (measured
# in bytes, so multibyte text stays within the cap too).
#
# A marked session also records its own id (from the hook's JSON on stdin) in
# ${XDG_STATE_HOME:-~/.local/state}/lane-control/sessions/<checkout, each byte not a letter or digit as ->/
# <role>.claude, so the idle signal (claude/adapter.py idle_minutes) reads that session's transcript and no other.
[ -n "${LANE_ROLE:-}" ] && [ -n "${LANE_PERSONA:-}" ] || exit 0

record_session() {
    [ -t 0 ] && return 0
    sid=$(cat 2>/dev/null | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([A-Za-z0-9_-]*\)".*/\1/p' | head -n 1)
    [ -n "$sid" ] && [ "${#sid}" -le 200 ] || return 0  # the id the reader accepts: 1 to 200 characters
    case "$LANE_ROLE" in *[!A-Za-z0-9-]* | "") return 0 ;; esac
    dir=$(cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null && pwd -P) || return 0
    case "${XDG_STATE_HOME:-}" in /*) state=$XDG_STATE_HOME ;; *) state=$HOME/.local/state ;; esac
    folder=$state/lane-control/sessions/$(printf '%s' "$dir" | LC_ALL=C tr -c 'A-Za-z0-9' '-')
    mkdir -p "$folder" 2>/dev/null || return 0
    # a sandboxed session writes this folder (SRT-5): nothing is written through a name already there (a link, a
    # FIFO): noclobber refuses a file that is there, and a name that is anything at all is left alone
    { [ -e "$folder/.$LANE_ROLE.claude.$$" ] || [ -L "$folder/.$LANE_ROLE.claude.$$" ]; } && return 0
    (set -C && printf '%s\n' "$sid" >"$folder/.$LANE_ROLE.claude.$$") 2>/dev/null || return 0
    # r1 m3: the final name may be a link to a folder (planted inside): mv would move the file into that folder. -T
    # renames onto the name itself (a link there is replaced, a folder refuses); without -T (not GNU mv) a link or a
    # folder at the name is left alone and nothing is recorded
    if ! mv -fT "$folder/.$LANE_ROLE.claude.$$" "$folder/$LANE_ROLE.claude" 2>/dev/null; then
        if [ -L "$folder/$LANE_ROLE.claude" ] || [ -d "$folder/$LANE_ROLE.claude" ]; then
            rm -f "$folder/.$LANE_ROLE.claude.$$"
        else
            mv -f "$folder/.$LANE_ROLE.claude.$$" "$folder/$LANE_ROLE.claude" 2>/dev/null
        fi
    fi
    rm -f "$folder/.$LANE_ROLE.claude.$$" 2>/dev/null
    return 0
}
record_session

files=""
names=""
lost=""
rest=$LANE_PERSONA:
while [ -n "$rest" ]; do
    f=${rest%%:*}
    rest=${rest#*:}
    if [ -n "$f" ] && [ -z "$files$lost" ] && ! { [ -f "$f" ] && [ -r "$f" ]; }; then
        lost="[lane-control] Your persona $f cannot be read: stop and run lane-control doctor; what follows is not your whole persona."
    fi
    [ -n "$f" ] && [ -f "$f" ] && [ -r "$f" ] || continue
    files="$files$f
"
    names="${names:+$names, }$f"
done
[ -n "$files$lost" ] || exit 0
[ -z "$lost" ] || printf '%s\n\n' "$lost"
[ -n "$files" ] || exit 0

all() {
    first=1
    printf '%s' "$files" | while IFS= read -r f; do
        [ "$first" = 1 ] || printf '\n'
        first=0
        cat -- "$f" 2>/dev/null
    done
}

whole=9800 # bytes printed as they are; a little under the cap
size=$(all | wc -c) || exit 0
if [ "$size" -le "$whole" ]; then
    all
    exit 0
fi
header="[lane-control] Your persona is longer than a session-start hook can show, so only its start is below."
case "$names" in
*", "*) header="$header Read these files now, in full and in this order, before anything else, and follow them: $names" ;;
*) header="$header Read the whole file now, before anything else, and follow it: $names" ;;
esac
budget=$((9400 - ${#header} - ${#lost}))
printf '%s\n\n' "$header"
[ "$budget" -gt 0 ] && all | head -c "$budget" 2>/dev/null | sed '$d'
exit 0
