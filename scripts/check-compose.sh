#!/usr/bin/env bash
# Валит CI, если docker-compose.yml расходится с чек-листом изоляции.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "check-compose: docker not found" >&2
  exit 1
fi

tmp_env="$(mktemp)"
trap 'rm -f "$tmp_env"' EXIT
cat >"$tmp_env" <<EOF
AINET_TOKEN_KEY=$(head -c 32 /dev/urandom | base64 | tr -d '\n')
AINET_CAPTCHA_KEY=$(head -c 32 /dev/urandom | base64 | tr -d '\n')
AINET_MODERATION_MODE=proxy
AINET_MODERATION_URL=http://llm-proxy:8080/v1/moderate
AINET_JUDGE_URL=http://llm-proxy:8080/v1/judge
EOF

export AINET_ENV_FILE="$tmp_env"
export AINET_IMAGE="${AINET_IMAGE:-ainet-app@sha256:$(printf '0%.0s' {1..64})}"
export AINET_LLM_PROXY_IMAGE="${AINET_LLM_PROXY_IMAGE:-ainet-llm-proxy@sha256:$(printf '1%.0s' {1..64})}"

config="$(docker compose -f docker-compose.yml config --format json)"

python3 - "$config" <<'PY'
import json
import sys

cfg = json.loads(sys.argv[1])
services = cfg["services"]
assert set(services) == {"app", "llm-proxy"}, services.keys()

app = services["app"]
assert app.get("runtime") == "runsc", "runtime must be runsc"
assert app.get("pids_limit") == 256, "pids_limit must be 256"
assert not app.get("ports"), "ports must be absent"
assert app.get("read_only") is True, "read_only rootfs required"
assert "ALL" in app.get("cap_drop", []), "cap_drop ALL required"
assert "no-new-privileges:true" in app.get("security_opt", []), "no-new-privileges required"
assert app.get("user") == "10001:10001", "non-root user required"
assert "build" not in app, "build is forbidden in runtime compose"
assert "@sha256:" in app.get("image", ""), "app image must be pinned by digest"
assert int(app.get("mem_limit")) == 402653184, "mem_limit 384m required"
assert int(app.get("memswap_limit")) == 402653184, "swap must be disabled"
assert str(app.get("cpus")) == "0.75", "cpus 0.75 required"

assert "internal" in app["networks"], "app must join the internal network"
assert "ipv4_address" not in app["networks"]["internal"], "no static addresses in the reference compose"

proxy = services["llm-proxy"]
assert proxy.get("runtime") == "runc", "proxy runtime must be runc"
assert not proxy.get("ports"), "proxy ports must be absent"
assert proxy.get("read_only") is True, "proxy read_only required"
assert "build" not in proxy, "proxy build is forbidden in runtime compose"
assert "@sha256:" in proxy.get("image", ""), "proxy image must be pinned by digest"
assert set(proxy["networks"]) == {"internal", "hostlink"}, proxy["networks"].keys()

assert cfg["networks"]["internal"].get("external") is True, "internal network must be external"
assert cfg["networks"]["internal"].get("name") == "ainet_internal"
assert cfg["networks"]["hostlink"].get("external") is True, "hostlink network must be external"

# `docker compose config` раскрывает env_file в environment и теряет `required`.
compose_text = open("docker-compose.yml", encoding="utf-8").read()
assert "path: ${AINET_ENV_FILE:-./app.env}" in compose_text, "env_file path mismatch"
assert "required: true" in compose_text, "env_file must be required: true"
assert "ipv4_address" not in compose_text, "static addresses are not published"

volumes = app.get("volumes", [])
targets = {item["target"] for item in volumes if isinstance(item, dict)}
assert targets == {"/data"}, f"only /data volume allowed, got {targets}"
assert app.get("tmpfs"), "/tmp tmpfs required"
assert any("noexec" in item for item in app.get("tmpfs", [])), "tmpfs noexec required"

print("check-compose: ok")
PY
