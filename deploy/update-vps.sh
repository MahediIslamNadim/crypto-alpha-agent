#!/usr/bin/env bash
# One-command Docker-free Ubuntu VPS updater for CryptoAlpha AI Agent (venv + systemd + Nginx).
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/crypto-alpha-agent}"
BRANCH="${BRANCH:-main}"
SERVICE_NAME="${SERVICE_NAME:-crypto-alpha}"
VENV_DIR="${VENV_DIR:-${APP_DIR}/.venv}"
SKIP_TESTS="${1:-}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/api/health}"

echo "[1/6] Updating repository in ${APP_DIR} (branch: ${BRANCH})..."
cd "${APP_DIR}"
git fetch --prune origin "${BRANCH}"
git checkout "${BRANCH}"
git pull --ff-only origin "${BRANCH}"

echo "[2/6] Preparing Python virtual environment (${VENV_DIR})..."
if [[ ! -d "${VENV_DIR}" ]]; then
  python3 -m venv "${VENV_DIR}"
fi
source "${VENV_DIR}/bin/activate"
pip install --quiet --upgrade pip
pip install --quiet -e ".[dev]" || pip install --quiet -e .

if [[ "${SKIP_TESTS}" != "--skip-tests" ]]; then
  echo "[3/6] Running ruff check and pytest..."
  if command -v ruff >/dev/null 2>&1; then
    ruff check src tests
  fi
  pytest -q
else
  echo "[3/6] Skipping tests (--skip-tests)."
fi

echo "[4/6] Reloading systemd and restarting ${SERVICE_NAME}.service..."
if [[ -f "${APP_DIR}/deploy/crypto-alpha.service" ]]; then
  sudo cp "${APP_DIR}/deploy/crypto-alpha.service" "/etc/systemd/system/${SERVICE_NAME}.service"
fi
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}.service"
sudo systemctl restart "${SERVICE_NAME}.service"

echo "[5/6] Validating Nginx configuration (if installed)..."
if command -v nginx >/dev/null 2>&1; then
  sudo nginx -t
  sudo systemctl reload nginx
fi

echo "[6/6] Verifying health endpoint (${HEALTH_URL})..."
if command -v curl >/dev/null 2>&1; then
  for i in 1 2 3 4 5; do
    if curl -fsS "${HEALTH_URL}" >/dev/null 2>&1; then
      echo "CryptoAlpha AI Agent is healthy!"
      exit 0
    fi
    sleep 2
  done
  echo "Warning: health endpoint did not respond yet. Check: sudo journalctl -u ${SERVICE_NAME} -n 50"
fi
