# Shared by the watch scripts: loads the config, defines budget helpers.

# lc_root: the lane-control checkout of the running script, found by its marker file (symlinks resolved).
lc_root() {
  local d; d=$(dirname "$(readlink -f "$0")")
  while :; do
    [ -f "$d/.lane-control-root" ] && { echo "$d"; return 0; }
    [ "$d" = / ] && { echo "lane-control root not found" >&2; return 1; }
    d=$(dirname "$d")
  done
}
CONF="${PLAYBOOK_CONFIG:-$HOME/.config/rove/playbook.conf.sh}"
declare -A COORD_CEILING_ADD=( )   # default: no per-project raise (config may override)
declare -A COORD_REPO=( )
declare -A COORD_SPACE=( )         # project -> Cotal space of its coordinator: the window guard's only target list
declare -A COORD_SLOTS=( )         # parallel working lanes a project should keep busy (default 1)
[ -r "$CONF" ] || { echo "no config: $CONF (copy config.example.sh)" >&2; exit 2; }
# shellcheck disable=SC1090
. "$CONF"

# The step margins (lc-16m): each step is the ceiling minus its margin, and the machine sets them in its config
# (PRESSURE_MARGIN, STEP_NO_NEW, STEP_WIP_STOP, STEP_STOP_ALL; a large plan runs 7/4/2/1). Left out: 15/7/4/2. They must be
# whole numbers without a leading zero (bash reads 08 as octal) that fall strictly from the pressure margin to the stop
# margin (equal ones skip a step; the stop margin may be 0). Otherwise the defaults apply, the cautious ones, said once.
PRESSURE_MARGIN=${PRESSURE_MARGIN:-15} STEP_NO_NEW=${STEP_NO_NEW:-7} STEP_WIP_STOP=${STEP_WIP_STOP:-4} STEP_STOP_ALL=${STEP_STOP_ALL:-2}
margins_ok=1
for _m in "$PRESSURE_MARGIN" "$STEP_NO_NEW" "$STEP_WIP_STOP" "$STEP_STOP_ALL"; do
  [[ "$_m" =~ ^(0|[1-9][0-9]*)$ ]] || margins_ok=
done
if [ -n "$margins_ok" ] && ! { [ "$PRESSURE_MARGIN" -gt "$STEP_NO_NEW" ] && [ "$STEP_NO_NEW" -gt "$STEP_WIP_STOP" ] &&
                              [ "$STEP_WIP_STOP" -gt "$STEP_STOP_ALL" ]; }; then margins_ok=; fi
if [ -z "$margins_ok" ]; then
  echo "lane-control: the budget margins ($PRESSURE_MARGIN/$STEP_NO_NEW/$STEP_WIP_STOP/$STEP_STOP_ALL) are not whole numbers without a leading zero that fall strictly from PRESSURE_MARGIN to STEP_NO_NEW, STEP_WIP_STOP and STEP_STOP_ALL: using 15/7/4/2" >&2
  PRESSURE_MARGIN=15 STEP_NO_NEW=7 STEP_WIP_STOP=4 STEP_STOP_ALL=2
fi
unset _m margins_ok

# metered budgets: those with a usage feed
metered() { local b; for b in "${!BUDGET_USAGE[@]}"; do [ -n "${BUDGET_USAGE[$b]}" ] && echo "$b"; done; }
# budget_ceiling <budget>: percent
budget_ceiling() {
  local c=${BUDGET_CEILING[$1]:-}
  case "$c" in
    file:*) # a whole number from the file; anything else (no ceiling, null, text, no file) is the default, never 0
            c=$(jq -r 'if (.ceiling | type) == "number" then (.ceiling | floor) else empty end' "${c#file:}" 2>/dev/null)
            [[ "$c" =~ ^[0-9]+$ ]] && echo "$c" || echo "$DEFAULT_CEILING" ;;
    '')     echo "$DEFAULT_CEILING" ;;
    *)      echo "$c" ;;
  esac
}
# project_ceiling <file> <project>: that project's own weekly ceiling (percent, a decimal is rounded down) from the ceiling
# file's .projects.<project>.ceiling. Prints it and returns 0; returns 1 when there is none; returns 2 when the file is not
# valid JSON (the caller says so once). The file is the one a budget's BUDGET_CEILING names (file:<path>): the machine
# coordinator records a project's raise there.
project_ceiling() {
  local v
  [ -r "$1" ] || return 1
  v=$(jq -r --arg p "$2" '.projects[$p].ceiling | if type == "number" then floor else empty end' "$1" 2>/dev/null) || return 2
  [[ "$v" =~ ^[0-9]+$ ]] || return 1
  echo "$v"
}
# budget_usage <budget>: "<weekly%> <window%>"; a failed feed reads "100 100" (fail safe: blocks night launches)
budget_usage() { local o; o=$(bash -c "${BUDGET_USAGE[$1]}" 2>/dev/null) && [ -n "$o" ] && echo "$o" || echo "100 100"; }
# budget_tiers <budget>: tiers drawing on it
budget_tiers() { local t; for t in $TIERS; do [ "${TIER_BUDGET[$t]:-}" = "$1" ] && printf '%s ' "$t"; done; }
MEMINFO="${GUARD_MEMINFO:-/proc/meminfo}"
mem_avail_gb() { awk '/MemAvailable/{print int($2/1048576)}' "$MEMINFO"; }
swap_used_gb() { awk '/SwapTotal/{t=$2}/SwapFree/{f=$2}END{print int((t-f)/1048576)}' "$MEMINFO"; }
