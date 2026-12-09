#!/usr/bin/env bash
set -euo pipefail

# Unified Nexus Research Workspace launcher (monorepo mode).
# Strips sandbox proxy/cert variables to prevent dead loopback proxy leaks
# and launches the Nexus Workbench, which auto-supervises the 7860 Python backend
# and 17-tool nexus_research MCP server.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
HARNESS_DIR="${REPO_ROOT}/harness"

if [ -z "${ASSISTANT_DATA_DIR:-}" ]; then
  if [ "$(uname -s)" = "Darwin" ] && [ -d "${HOME}/Library/Application Support/ResearchAssistant" ]; then
    export ASSISTANT_DATA_DIR="${HOME}/Library/Application Support/ResearchAssistant"
  else
    export ASSISTANT_DATA_DIR="${REPO_ROOT}/memory_store"
  fi
fi

export NO_PROXY="127.0.0.1,localhost,::1"
export no_proxy="127.0.0.1,localhost,::1"

PNPM_MJS_DEFAULT="${HOME}/Library/pnpm/package-manager-store/v11/links/@pnpm/exe/11.28.5/078034844d1f4b138ccdd89e896681d7fa005446f050e2d6cad94e286d105c97/node_modules/@pnpm/exe/dist/pnpm.mjs"

cd "${HARNESS_DIR}"
if [ -f "${PNPM_MJS_DEFAULT}" ]; then
  if [ "$#" -gt 0 ]; then
    exec env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy -u ALL_PROXY -u all_proxy -u NODE_EXTRA_CA_CERTS -u SSL_CERT_FILE -u REQUESTS_CA_BUNDLE \
      node "${PNPM_MJS_DEFAULT}" run start:web -- "$@"
  else
    exec env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy -u ALL_PROXY -u all_proxy -u NODE_EXTRA_CA_CERTS -u SSL_CERT_FILE -u REQUESTS_CA_BUNDLE \
      node "${PNPM_MJS_DEFAULT}" run start:web
  fi
else
  if [ "$#" -gt 0 ]; then
    exec env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy -u ALL_PROXY -u all_proxy -u NODE_EXTRA_CA_CERTS -u SSL_CERT_FILE -u REQUESTS_CA_BUNDLE \
      pnpm run start:web -- "$@"
  else
    exec env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy -u ALL_PROXY -u all_proxy -u NODE_EXTRA_CA_CERTS -u SSL_CERT_FILE -u REQUESTS_CA_BUNDLE \
      pnpm run start:web
  fi
fi
