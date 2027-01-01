#!/usr/bin/env bash
# System-level "reinstall manifest" backup for this host (Ubuntu 24.04).
#
# THIS IS NOT YET a full personal-data backup. It captures what is needed to
# rebuild the OS + installed software after a fresh install:
#   - dpkg/apt package selections (dpkg --get-selections, apt-mark showmanual)
#   - snap package list
#   - enabled systemd services
#   - the db user's crontab
#   - pipx / pip --user installed packages
#   - a best-effort copy of /etc (readable files only, as the db user)
#
# It deliberately does NOT yet include the owner's personal data (Dokumentumok
# ~18G, etc.) -- see README.txt written into the archive for why: the
# restricted TeraNAS backup account only has ~29G free on its own home
# partition (the big storage volumes are root-owned, not
# writable by that account, by the same restricted-account design used for
# the existing Marveen app backup). 18G+ of Documents cannot be safely rotated
# (upload-then-prune needs headroom for both copies at once) in that budget.
# Flagged to the owner; this script stays small-and-safe until that's sorted.
#
# Output: backups/system-manifest-YYYYmmdd-HHMMSS.tar.gz (local), then
# pushed to the NAS under ~/system-manifest-backup/ (separate from
# ~/marveen-backups/, same SSH key/user as backup-to-teranas.sh).
# Retention: keeps the most recent 6 archives, both locally and on the NAS.
set -euo pipefail
umask 077

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-${REPO_ROOT}/backups}"
# NAS_HOST/NAS_USER have no built-in default on purpose: the real values are
# this install's own local-network address and account name, so each install
# sets TERANAS_BACKUP_HOST/TERANAS_BACKUP_USER itself (e.g. in .env).
NAS_HOST="${TERANAS_BACKUP_HOST:-}"
NAS_USER="${TERANAS_BACKUP_USER:-}"
NAS_DIR="${TERANAS_BACKUP_DIR_SYS:-system-manifest-backup}"
SSH_KEY="${TERANAS_BACKUP_KEY:-${HOME}/.ssh/teranas-backup}"
SSH_OPTS=(-i "${SSH_KEY}" -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new)
STAMP="$(date +%Y%m%d-%H%M%S)"
KEEP=6

if [[ -z "${NAS_HOST}" || -z "${NAS_USER}" ]]; then
  echo "system-manifest-backup: TERANAS_BACKUP_HOST and TERANAS_BACKUP_USER must be set (no default -- install-specific)." >&2
  exit 1
fi

fail() {
  echo "system-manifest-backup: FAILED -- $1" >&2
  if [[ -x "${REPO_ROOT}/scripts/agent-msg.sh" ]]; then
    bash "${REPO_ROOT}/scripts/agent-msg.sh" toni-shark toni-shark \
      "[MENTES] system-manifest-backup ELBUKOTT $(date +%Y%m%d-%H%M%S)-kor: $1" \
      >/dev/null 2>&1 || true
  fi
  exit 1
}

mkdir -p "${BACKUP_DIR}"
STAGE="$(mktemp -d "${BACKUP_DIR}/.sysmanifest-stage.XXXXXX")"
trap 'rm -rf "${STAGE}"' EXIT

dpkg --get-selections > "${STAGE}/dpkg-selections.txt" 2>&1 || true
apt-mark showmanual > "${STAGE}/apt-mark-manual.txt" 2>&1 || true
snap list > "${STAGE}/snap-list.txt" 2>&1 || echo "snap not available" > "${STAGE}/snap-list.txt"
systemctl list-unit-files --state=enabled > "${STAGE}/systemd-enabled.txt" 2>&1 || true
crontab -l > "${STAGE}/crontab-db.txt" 2>&1 || echo "no crontab" > "${STAGE}/crontab-db.txt"
pipx list > "${STAGE}/pipx-list.txt" 2>&1 || true
pip list --user > "${STAGE}/pip-user-list.txt" 2>&1 || true

cp -a /etc "${STAGE}/etc" 2>/dev/null || true

cat > "${STAGE}/README.txt" <<'EOF'
System manifest backup -- reinstall recipe for this host (Ubuntu 24.04).

Restore order after a fresh Ubuntu 24.04 install:
  1. sudo apt-get update
  2. sudo dpkg --set-selections < dpkg-selections.txt
  3. sudo apt-get dselect-upgrade -y        (or: xargs -a apt-mark-manual.txt sudo apt install -y)
  4. Re-install snaps listed in snap-list.txt (sudo snap install <name>)
  5. Re-enable services from systemd-enabled.txt (sudo systemctl enable <unit>)
  6. Restore crontab-db.txt: crontab crontab-db.txt
  7. Reinstall pipx/pip --user packages from pipx-list.txt / pip-user-list.txt
  8. Diff-restore etc/ onto /etc by hand (do NOT blind-overwrite -- compare first)

KNOWN GAP (flagged to the owner, 2026-10-01): this does NOT yet include
The owner's personal data (Documents ~18G, downloads, browser profile, etc).
The TeraNAS backup account has ~29G free, not enough to safely rotate an
18G+ archive. Needs either more storage granted to the NAS account
(the big storage volumes have terabytes free but are
root-owned on the NAS side) or a different target. See docs/MIGRATION.md
and the full-system-backup kanban card for status.
EOF

ARCHIVE="${BACKUP_DIR}/system-manifest-${STAMP}.tar.gz"
tar -czf "${ARCHIVE}" -C "${STAGE}" .

cd "${BACKUP_DIR}"
ls -1t system-manifest-*.tar.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f --

ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "mkdir -p ~/${NAS_DIR} && chmod 700 ~/${NAS_DIR}" \
  || fail "nem sikerult a NAS celkonyvtarat elokesziteni"

scp "${SSH_OPTS[@]}" "${ARCHIVE}" "${NAS_USER}@${NAS_HOST}:${NAS_DIR}/$(basename "${ARCHIVE}")" \
  || fail "feltoltes sikertelen"

REMOTE_LIST="$(mktemp)"
trap 'rm -rf "${STAGE}"; rm -f "${REMOTE_LIST}"' EXIT
ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "ls -1t ~/${NAS_DIR}/system-manifest-*.tar.gz 2>/dev/null" > "${REMOTE_LIST}" || true
tail -n +$((KEEP + 1)) "${REMOTE_LIST}" | while IFS= read -r f; do
  [[ -z "${f}" ]] && continue
  ssh "${SSH_OPTS[@]}" "${NAS_USER}@${NAS_HOST}" "rm -f '${f}'" || true
done

echo "system-manifest-backup: kesz -- $(basename "${ARCHIVE}") feltoltve, $(du -h "${ARCHIVE}" | cut -f1)"
