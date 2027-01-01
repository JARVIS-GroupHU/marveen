#!/usr/bin/env bash
# Back up the owner's personal data directory (~18G) to the TeraNAS.
#
# This is the personal-data half of the full-system backup plan (kanban
# c0415432) -- the OS/software half is handled separately by
# system-manifest-backup.sh. It was blocked until 2026-10-03 because the
# NAS account's home directory lived on the small root filesystem
# (~28G free); the owner moved it to a larger volume (3+ TB free) that day.
#
# Same auth/transport as backup-to-teranas.sh: a dedicated key
# (~/.ssh/teranas-backup) for the restricted NAS user (no sudo, no
# rsync binary on the NAS -- plain scp over SFTP). Two-copy rotation on the
# REMOTE side (today's and the previous one); the local tarball is deleted
# after a successful upload, so this never holds ~18G twice on the source
# machine.
set -euo pipefail

# SOURCE_DIR/NAS_HOST/NAS_USER have no built-in default on purpose: the real
# values are this install's own home-directory layout and NAS address/account
# name, so each install sets PERSONAL_BACKUP_SOURCE/TERANAS_BACKUP_HOST/
# TERANAS_BACKUP_USER itself (e.g. in .env).
SOURCE_DIR="${PERSONAL_BACKUP_SOURCE:-}"
NAS_HOST="${TERANAS_BACKUP_HOST:-}"
NAS_USER="${TERANAS_BACKUP_USER:-}"
NAS_DIR="${TERANAS_PERSONAL_DIR:-personal-data-backup}"
SSH_KEY="${TERANAS_BACKUP_KEY:-${HOME}/.ssh/teranas-backup}"
SSH_OPTS=(-i "${SSH_KEY}" -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new)
KEEP=2

if [[ -z "${SOURCE_DIR}" || -z "${NAS_HOST}" || -z "${NAS_USER}" ]]; then
  echo "personal-data-backup: PERSONAL_BACKUP_SOURCE, TERANAS_BACKUP_HOST and TERANAS_BACKUP_USER must be set (no default -- install-specific)." >&2
  exit 1
fi

TS="$(date +%Y%m%d-%H%M%S)"
ARCHIVE_NAME="personal-data-${TS}.tar.gz"
TMP_DIR="$(mktemp -d)"
ARCHIVE="${TMP_DIR}/${ARCHIVE_NAME}"
trap 'rm -rf "${TMP_DIR}"' EXIT

fail() {
  echo "personal-data-backup: FAILED -- $1" >&2
  if [[ -x "$(dirname "${BASH_SOURCE[0]}")/agent-msg.sh" ]]; then
    bash "$(dirname "${BASH_SOURCE[0]}")/agent-msg.sh" toni-shark toni-shark \
      "[MENTES] Szemelyes-adat TeraNAS-push ELBUKOTT ${TS}-kor: $1" \
      >/dev/null 2>&1 || true
  fi
  exit 1
}

[[ -d "${SOURCE_DIR}" ]] || fail "forrás nem létezik: ${SOURCE_DIR}"

echo "personal-data-backup: tar készítése (${SOURCE_DIR}) ..."
tar -czf "${ARCHIVE}" -C "$(dirname "${SOURCE_DIR}")" "$(basename "${SOURCE_DIR}")" \
  || fail "tar sikertelen"

SIZE="$(du -h "${ARCHIVE}" | cut -f1)"
echo "personal-data-backup: archívum kész (${SIZE}), feltöltés ..."

ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "mkdir -p ~/${NAS_DIR} && chmod 700 ~/${NAS_DIR}" \
  || fail "nem sikerült a NAS célkönyvtárat előkészíteni"

scp "${SSH_OPTS[@]}" "${ARCHIVE}" "${NAS_USER}@${NAS_HOST}:${NAS_DIR}/${ARCHIVE_NAME}" \
  || fail "feltöltés sikertelen"

REMOTE_SIZE="$(ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "stat -c %s ~/${NAS_DIR}/${ARCHIVE_NAME}" 2>/dev/null || echo 0)"
LOCAL_SIZE="$(stat -c %s "${ARCHIVE}")"
[[ "${REMOTE_SIZE}" == "${LOCAL_SIZE}" ]] || fail "méret-eltérés feltöltés után (local=${LOCAL_SIZE} remote=${REMOTE_SIZE})"

# Rotation: keep only the KEEP most recent archives on the NAS.
ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" \
  "ls -1t ~/${NAS_DIR}/personal-data-*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f" \
  || fail "régi archívumok törlése sikertelen"

REMAINING="$(ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "ls -1 ~/${NAS_DIR}/personal-data-*.tar.gz 2>/dev/null | wc -l")"

echo "personal-data-backup: kész -- ${ARCHIVE_NAME} (${SIZE}) feltöltve, méret ellenőrizve (${LOCAL_SIZE} byte), ${REMAINING} archívum a NAS-on megmaradt (max ${KEEP})"
