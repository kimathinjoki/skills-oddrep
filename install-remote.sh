#!/bin/sh
# Remote installer for the Codex <-> Claude collaboration skills.
#
# Deliberately POSIX sh, not Bash: it must run before anything is known about
# the host shell. The bundle's own install.sh needs Bash 4, which stock macOS
# does not ship, so this script locates a suitable Bash itself.
#
# It installs skills. It never activates Git hooks, changes Git configuration,
# installs system packages, or authenticates a CLI. Those stay explicit
# operator decisions, exactly as they are for a local install.
#
#   curl -fsSL https://raw.githubusercontent.com/kimathinjoki/skills-oddrep/main/install-remote.sh | sh
#
# Review before piping to a shell:
#
#   curl -fsSLO https://raw.githubusercontent.com/kimathinjoki/skills-oddrep/main/install-remote.sh
#   less install-remote.sh
#   sh install-remote.sh --dry-run

set -eu

DEFAULT_SOURCE_REPO="kimathinjoki/skills-oddrep"
DEFAULT_SOURCE_REF="main"

source_repo="${CODEX_CLAUDE_SKILLS_REPO:-$DEFAULT_SOURCE_REPO}"
source_ref="${CODEX_CLAUDE_SKILLS_REF:-$DEFAULT_SOURCE_REF}"
REMOTE_INSTALL_URL="https://raw.githubusercontent.com/$DEFAULT_SOURCE_REPO/$DEFAULT_SOURCE_REF/install-remote.sh"
from_dir=""
repo_target=""
force=0
dry_run=0
skip_frontend_delegation=0
work_root=""

usage() {
  cat <<'EOF'
Usage:
  install-remote.sh [options]

Scope (choose one):
  --user                 Install skills for the current user (default)
  --repo PATH            Install into one Git repository, including review-hooks/

Options:
  --ref REF              Branch, tag, or commit to install (default: main)
  --source-repo OWNER/NAME
                         GitHub repository to fetch from
  --from-dir PATH        Install from an existing bundle directory; skip download
  --force                Overwrite user-level skills that have local drift
  --skip-frontend-delegation
                         Omit the frontend skill, which encodes an
                         apps/web + TanStack + pnpm layout
  --dry-run              Report the resolved plan without writing anything
  --help                 Show this help

Environment:
  CODEX_CLAUDE_SKILLS_REPO, CODEX_CLAUDE_SKILLS_REF override the defaults.

A --user install never touches Git hooks. Activate them per repository:
  <bundle>/review-hooks/install.sh --repo /path/to/repo --profile generic --dry-run
EOF
}

info() {
  printf '[skills-remote] %s\n' "$1"
}

warn() {
  printf '[skills-remote] %s\n' "$1" >&2
}

die() {
  printf '[skills-remote] %s\n' "$1" >&2
  exit 2
}

cleanup() {
  if [ -n "$work_root" ] && [ -d "$work_root" ]; then
    rm -rf "$work_root"
  fi
}
trap cleanup EXIT HUP INT TERM

while [ "$#" -gt 0 ]; do
  case "$1" in
    --user)
      repo_target=""
      shift
      ;;
    --repo)
      [ "$#" -ge 2 ] || {
        usage >&2
        exit 2
      }
      repo_target="$2"
      shift 2
      ;;
    --ref)
      [ "$#" -ge 2 ] || {
        usage >&2
        exit 2
      }
      source_ref="$2"
      shift 2
      ;;
    --source-repo)
      [ "$#" -ge 2 ] || {
        usage >&2
        exit 2
      }
      source_repo="$2"
      shift 2
      ;;
    --from-dir)
      [ "$#" -ge 2 ] || {
        usage >&2
        exit 2
      }
      from_dir="$2"
      shift 2
      ;;
    --force)
      force=1
      shift
      ;;
    --skip-frontend-delegation)
      skip_frontend_delegation=1
      shift
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    --help | -h)
      usage
      exit 0
      ;;
    *)
      printf 'Unknown option: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

# ----- platform report ------------------------------------------------------

uname_s="$(uname -s 2>/dev/null || printf 'unknown')"
case "$uname_s" in
  Linux) platform="linux" ;;
  Darwin) platform="macos" ;;
  MINGW* | MSYS* | CYGWIN*) platform="windows-posix" ;;
  *) platform="$uname_s" ;;
esac
info "platform: $platform"

if [ "$platform" = "windows-posix" ]; then
  warn "Git Bash and MSYS route python3 to a Windows interpreter, which has no"
  warn "fcntl module. review_gate and subagent_ledger.py cannot run there."
  warn "Use WSL for the review hooks, or install skills only."
fi

# ----- locate a Bash 4+ for the bundle installer ----------------------------

find_bash4() {
  for candidate in \
    /opt/homebrew/bin/bash \
    /usr/local/bin/bash \
    /bin/bash \
    /usr/bin/bash; do
    [ -x "$candidate" ] || continue
    major="$("$candidate" -c 'printf "%s" "${BASH_VERSINFO[0]}"' 2>/dev/null || printf '0')"
    case "$major" in
      '' | *[!0-9]*) continue ;;
    esac
    if [ "$major" -ge 4 ]; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  # Fall back to whatever bash is first on PATH.
  candidate="$(command -v bash 2>/dev/null || printf '')"
  if [ -n "$candidate" ]; then
    major="$("$candidate" -c 'printf "%s" "${BASH_VERSINFO[0]}"' 2>/dev/null || printf '0')"
    case "$major" in
      '' | *[!0-9]*) major=0 ;;
    esac
    if [ "$major" -ge 4 ]; then
      printf '%s' "$candidate"
      return 0
    fi
  fi
  return 1
}

# ----- obtain the bundle ----------------------------------------------------

# Sets the globals work_root and bundle_root. Deliberately not a command
# substitution: a subshell would swallow the progress lines into the captured
# value and would lose the work_root the cleanup trap needs.
download_bundle() {
  work_root="$(mktemp -d 2>/dev/null || mktemp -d -t skills-remote)"
  archive="$work_root/bundle.tar.gz"
  # codeload accepts a branch, tag, or commit sha in the same position.
  url="https://codeload.github.com/$source_repo/tar.gz/$source_ref"
  info "fetching $source_repo@$source_ref"

  if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$url" -o "$archive" ||
      die "download failed: $url"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$archive" "$url" ||
      die "download failed: $url"
  else
    die "neither curl nor wget is available"
  fi

  command -v tar >/dev/null 2>&1 || die "tar is required to extract the bundle"
  mkdir -p "$work_root/extract"
  tar -xzf "$archive" -C "$work_root/extract" ||
    die "the downloaded archive could not be extracted"

  # GitHub names the archive root <repo>-<ref with slashes replaced>. Resolve
  # it by inspection rather than reconstructing that transformation.
  extracted=""
  for entry in "$work_root/extract"/*; do
    [ -d "$entry" ] || continue
    if [ -n "$extracted" ]; then
      die "archive contains more than one root directory"
    fi
    extracted="$entry"
  done
  [ -n "$extracted" ] || die "archive contained no bundle directory"
  bundle_root="$extracted"
}

bundle_root=""
if [ -n "$from_dir" ]; then
  [ -d "$from_dir" ] || die "--from-dir is not a directory: $from_dir"
  bundle_root="$(cd "$from_dir" && pwd)"
  info "using local bundle: $bundle_root"
else
  download_bundle
fi

for required in .claude/skills .agents/skills install.sh review-hooks; do
  [ -e "$bundle_root/$required" ] ||
    die "bundle is missing $required; wrong ref or incomplete download"
done

# ----- repository scope delegates to the bundle installer -------------------

if [ -n "$repo_target" ]; then
  command -v git >/dev/null 2>&1 || die "git is required for a repository install"
  repo_root="$(git -C "$repo_target" rev-parse --show-toplevel 2>/dev/null || printf '')"
  [ -n "$repo_root" ] || die "not a Git repository: $repo_target"

  bash_bin="$(find_bash4 || printf '')"
  if [ -z "$bash_bin" ]; then
    current_bash="$(bash -c 'printf "%s" "$BASH_VERSION"' 2>/dev/null || printf 'unknown')"
    warn "a repository install needs Bash 4 or newer; this host has $current_bash."
    warn ""
    warn "Recommended: upgrade Bash, then rerun this command."
    # Name the concrete command for the host rather than "use your package
    # manager": the operator running curl | sh is often not the person who
    # provisioned the machine.
    if command -v brew >/dev/null 2>&1; then
      warn "  brew install bash"
    elif command -v apt-get >/dev/null 2>&1; then
      warn "  sudo apt-get update && sudo apt-get install -y bash"
    elif command -v dnf >/dev/null 2>&1; then
      warn "  sudo dnf install -y bash"
    elif command -v yum >/dev/null 2>&1; then
      warn "  sudo yum install -y bash"
    elif command -v apk >/dev/null 2>&1; then
      warn "  sudo apk add bash"
    elif command -v pacman >/dev/null 2>&1; then
      warn "  sudo pacman -S --needed --noconfirm bash"
    elif [ "$platform" = "macos" ]; then
      warn "  install Homebrew from https://brew.sh, then: brew install bash"
    else
      warn "  install Bash 4 or newer through this system's package manager"
    fi
    warn ""
    warn "Alternative: a user-level install needs no Bash at all and gives you"
    warn "every skill. Only review-hooks/ requires the repository install."
    warn "  curl -fsSL $REMOTE_INSTALL_URL | sh"
    die "no suitable Bash found for the repository installer"
  fi
  info "repository: $repo_root"
  info "installer shell: $bash_bin"

  if [ "$dry_run" = "1" ]; then
    info "dry run: would run install.sh against $repo_root"
    info "dry run: Git hooks would remain inactive"
    exit 0
  fi

  if [ "$force" = "1" ]; then
    "$bash_bin" "$bundle_root/install.sh" --repo "$repo_root" --force
  else
    "$bash_bin" "$bundle_root/install.sh" --repo "$repo_root"
  fi

  info "review-hooks/ was copied and remains inactive"
  info "activate deliberately:"
  info "  $repo_root/review-hooks/install.sh --repo \"$repo_root\" --profile generic --dry-run"
  exit 0
fi

# ----- user scope copies skills only ---------------------------------------

home_root="${HOME:-}"
[ -n "$home_root" ] || die "HOME is unset; pass --repo instead"

claude_dst="$home_root/.claude/skills"
agents_dst="$home_root/.agents/skills"

info "user skill roots:"
info "  $claude_dst"
info "  $agents_dst"

drift=0
planned=""

plan_skill() {
  src="$1"
  dst_root="$2"
  name="$(basename "$src")"
  dst="$dst_root/$name"

  # Both names, or the alias would install pointing at a primary that was
  # skipped and read as a broken skill rather than an absent one.
  if [ "$skip_frontend_delegation" = "1" ] &&
    { [ "$name" = "frontend" ] ||
      [ "$name" = "delegate-frontend-to-claude" ]; }; then
    info "skipping $name by request"
    return 0
  fi

  if [ -L "$dst" ]; then
    warn "refusing to write through symlinked destination: $dst"
    drift=1
    return 0
  fi
  if [ -e "$dst" ] && ! diff -qr "$src" "$dst" >/dev/null 2>&1; then
    warn "drift detected in $dst"
    drift=1
  fi
  planned="$planned$src	$dst
"
}

for skill_src in "$bundle_root"/.claude/skills/*; do
  [ -d "$skill_src" ] || continue
  plan_skill "$skill_src" "$claude_dst"
done
for skill_src in "$bundle_root"/.agents/skills/*; do
  [ -d "$skill_src" ] || continue
  plan_skill "$skill_src" "$agents_dst"
done

[ -n "$planned" ] || die "no skills were found in the bundle"

if [ "$drift" = "1" ] && [ "$force" != "1" ]; then
  warn "existing user skills differ from this bundle; nothing was written"
  warn "inspect the differences, then rerun with --force to update them"
  exit 2
fi

if [ "$dry_run" = "1" ]; then
  printf '%s' "$planned" | while IFS='	' read -r src dst; do
    [ -n "$src" ] || continue
    info "dry run: would install $dst"
  done
  info "dry run: Git hooks and Git configuration would remain untouched"
  exit 0
fi

mkdir -p "$claude_dst" "$agents_dst"
printf '%s' "$planned" | while IFS='	' read -r src dst; do
  [ -n "$src" ] || continue
  if [ -L "$dst" ]; then
    warn "symlinked destinations are never overwritten: $dst"
    continue
  fi
  rm -rf "$dst"
  mkdir -p "$dst"
  cp -R "$src"/. "$dst"/
  info "installed $dst"
done

info "user-level skills are installed"
info "Git hooks were not activated and Git configuration was not changed"

if ! command -v claude >/dev/null 2>&1; then
  warn "the Claude Code CLI is not on PATH; Claude-owned skills cannot run yet"
fi
if ! command -v codex >/dev/null 2>&1; then
  warn "the Codex CLI is not on PATH; Codex-owned skills cannot run yet"
fi

info "verify a target repository with:"
info "  <bundle>/doctor.sh --repo /path/to/repo"
