# Bounded public error annotations for native delivery jobs.
run_checked() {
  local label="$1" log="$RUNNER_TEMP/writ-native-stderr.log" status summary
  shift
  "$@" 2>"$log" || {
    status=$?
    cat "$log" >&2
    summary="$(tail -1 "$log" | LC_ALL=C tr -cd '[:print:]' | cut -c1-384)"
    summary=${summary:-"Command exited with status $status without an error message"}
    # Stderr stays visible even when the producer's stdout is a signed input.
    printf '::error title=%s::%s\n' "$label" "${summary//%/%25}" >&2
    return "$status"
  }
  cat "$log" >&2
}
