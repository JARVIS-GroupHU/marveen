#!/usr/bin/env bash
# Push the Marveen backup archive to the owner's local TeraNAS over SSH/scp.
#
# Runs scripts/backup.sh first to produce a fresh archive (and prune local
# retention to 14), then mirrors backups/ to the NAS: uploads archives the
# NAS doesn't have yet, deletes remote archives that local retention already
# pruned. No rsync binary on the NAS (measured 2026-09-29 -- Ubuntu 22.04,
# not installed, no sudo to add it), so this uses plain scp (OpenSSH 9+ scp
# runs over SFTP, needs no remote scp/rsync binary) plus ssh for listing and
# remote rm. Auth is a dedicated key (~/.ssh/teranas-backup) for a
# restricted NAS user (no sudo) whose only relevant access is its own home
# dir; ~/marveen-backups is chmod 700 since the archives carry live secrets.
# NAS_HOST/NAS_USER have no built-in default on purpose: the real values are
# this install's own local-network address and account name, so each install
# sets TERANAS_BACKUP_HOST/TERANAS_BACKUP_USER itself (e.g. in .env).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-${REPO_ROOT}/backups}"
NAS_HOST="${TERANAS_BACKUP_HOST:-}"
NAS_USER="${TERANAS_BACKUP_USER:-}"
NAS_DIR="${TERANAS_BACKUP_DIR:-marveen-backups}"
SSH_KEY="${TERANAS_BACKUP_KEY:-${HOME}/.ssh/teranas-backup}"
SSH_OPTS=(-i "${SSH_KEY}" -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new)

if [[ -z "${NAS_HOST}" || -z "${NAS_USER}" ]]; then
  echo "backup-to-teranas: TERANAS_BACKUP_HOST and TERANAS_BACKUP_USER must be set (no default -- install-specific)." >&2
  exit 1
fi

fail() {
  echo "backup-to-teranas: FAILED -- $1" >&2
  if [[ -x "${REPO_ROOT}/scripts/agent-msg.sh" ]]; then
    bash "${REPO_ROOT}/scripts/agent-msg.sh" toni-shark toni-shark \
      "[MENTES] TeraNAS-push ELBUKOTT $(date +%Y%m%d-%H%M%S)-kor: $1" \
      >/dev/null 2>&1 || true
  fi
  exit 1
}

bash "${REPO_ROOT}/scripts/backup.sh" || fail "helyi backup.sh nem futott le sikeresen"

ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "mkdir -p ~/${NAS_DIR} && chmod 700 ~/${NAS_DIR}" \
  || fail "nem sikerult a NAS celkonyvtarat elokesziteni"

LOCAL_LIST="$(mktemp)"
REMOTE_LIST="$(mktemp)"
trap 'rm -f "${LOCAL_LIST}" "${REMOTE_LIST}"' EXIT

ls -1 "${BACKUP_DIR}"/claudeclaw-*.tar.gz 2>/dev/null | xargs -n1 basename > "${LOCAL_LIST}" || true
ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "ls -1 ~/${NAS_DIR}/claudeclaw-*.tar.gz 2>/dev/null" \
  | xargs -n1 basename 2>/dev/null > "${REMOTE_LIST}" || true

uploaded=0
while IFS= read -r f; do
  [[ -z "${f}" ]] && continue
  if ! grep -qxF "${f}" "${REMOTE_LIST}"; then
    scp "${SSH_OPTS[@]}" "${BACKUP_DIR}/${f}" "${NAS_USER}@${NAS_HOST}:${NAS_DIR}/${f}" \
      || fail "feltoltes sikertelen: ${f}"
    uploaded=$((uploaded + 1))
  fi
done < "${LOCAL_LIST}"

pruned=0
while IFS= read -r f; do
  [[ -z "${f}" ]] && continue
  if ! grep -qxF "${f}" "${LOCAL_LIST}"; then
    ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "rm -f ~/${NAS_DIR}/${f}" \
      || fail "tavoli torles sikertelen: ${f}"
    pruned=$((pruned + 1))
  fi
done < "${REMOTE_LIST}"

echo "backup-to-teranas: kesz -- ${uploaded} uj archivum feltoltve, ${pruned} elavult torolve a NAS-on"
