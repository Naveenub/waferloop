# Sourced by the sandboxed entry points. Mirrors adapters/open/runner.py `check_runtime`
# (docs/sandbox-policy.md, docs/runtime-escape-review.md); test_sandbox_policy.py checks they agree.
# Sets RUNTIME_FLAG for `docker run`; exits 2 when the runtime is not allowed for the tenancy.
case "${WAFERLOOP_TENANCY:-single}" in
  single|multi) ;;
  *) echo "WAFERLOOP_TENANCY must be 'single' or 'multi'" >&2; exit 2 ;;
esac
case "${WAFERLOOP_SANDBOX_RUNTIME:-}" in
  "" | runsc | kata | kata-runtime | runc) ;;
  *) echo "WAFERLOOP_SANDBOX_RUNTIME='${WAFERLOOP_SANDBOX_RUNTIME}' is not an allowed runtime" >&2; exit 2 ;;
esac
if [ "${WAFERLOOP_TENANCY:-single}" = multi ]; then
  case "${WAFERLOOP_SANDBOX_RUNTIME:-}" in
    runsc | kata | kata-runtime) ;;
    *) echo "WAFERLOOP_TENANCY=multi requires WAFERLOOP_SANDBOX_RUNTIME=runsc|kata|kata-runtime" >&2; exit 2 ;;
  esac
fi
RUNTIME_FLAG="${WAFERLOOP_SANDBOX_RUNTIME:+--runtime=$WAFERLOOP_SANDBOX_RUNTIME}"
