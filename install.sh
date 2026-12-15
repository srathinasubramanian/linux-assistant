#!/usr/bin/env bash
# Linux Assistant installer.
#
#   ./install.sh                 core install (terminal + web UI, Claude and Ollama models)
#   ./install.sh --voice         also install speech input/output
#   ./install.sh --locked        use the exact versions in requirements-lock.txt
#   ./install.sh --no-launcher   don't create ~/.local/bin/linux-assistant
#   ./install.sh --yes           install missing system packages without asking (uses sudo)
#   ./install.sh --no-setup      skip the guided model setup at the end (run it later with
#                                linux-assistant --setup)
#   ./install.sh --uninstall     remove the launcher and .venv (your chats and settings stay)
#
# Safe to run again: it reuses what is already there. API keys are only handled by the guided
# setup at the end, which asks for them (hidden), checks them and saves them to .env (chmod 600).
set -euo pipefail

cd "$(dirname "$(readlink -f "$0")")"
PROJECT="$PWD"

VOICE=0 LOCKED=0 LAUNCHER=1 YES=0 UNINSTALL=0 SETUP=1
for arg in "$@"; do
  case "$arg" in
    --voice) VOICE=1 ;;
    --locked) LOCKED=1 ;;
    --no-launcher) LAUNCHER=0 ;;
    --yes|-y) YES=1 ;;
    --no-setup) SETUP=0 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (see ./install.sh --help)" >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then B=$'\e[1m' G=$'\e[32m' Y=$'\e[33m' R=$'\e[31m' N=$'\e[0m'; else B= G= Y= R= N=; fi
say()  { printf '%s==>%s %s\n' "$B" "$N" "$*"; }
ok()   { printf '%s  ✓%s %s\n' "$G" "$N" "$*"; }
warn() { printf '%s  !%s %s\n' "$Y" "$N" "$*"; }
die()  { printf '%sError:%s %s\n' "$R" "$N" "$*" >&2; exit 1; }

LAUNCHER_PATH="$HOME/.local/bin/linux-assistant"

if [ "$UNINSTALL" = 1 ]; then
  say "Uninstalling"
  if [ -L "$LAUNCHER_PATH" ] && [ "$(readlink -f "$LAUNCHER_PATH")" = "$PROJECT/.venv/bin/linux-assistant" ]; then
    rm -f "$LAUNCHER_PATH"; ok "Removed $LAUNCHER_PATH"
  fi
  rm -rf "$PROJECT/.venv"; ok "Removed $PROJECT/.venv"
  echo
  echo "Kept (delete them yourself if you want them gone):"
  echo "  $PROJECT                                  this folder (and models/, .env)"
  echo "  ${XDG_STATE_HOME:-$HOME/.local/state}/linux-assistant   chats, settings, audit log, backups"
  echo "  ~/LinuxAssistant                          files the assistant created for you"
  exit 0
fi

[ "$(uname -s)" = Linux ] || die "Linux Assistant runs on Linux only."
[ "$(id -u)" != 0 ] || die "Run this as your normal user, not root. It asks before using sudo."

# --- Which distribution? -------------------------------------------------------------------------
ID="" ID_LIKE="" PRETTY_NAME=""
# shellcheck disable=SC1091
[ -r /etc/os-release ] && . /etc/os-release
FAMILY=unknown
for id in $ID $ID_LIKE; do
  case "$id" in
    debian|ubuntu|linuxmint|pop|elementary|raspbian|kali) FAMILY=debian; break ;;
    fedora|rhel|centos|rocky|almalinux|ol|amzn) FAMILY=fedora; break ;;
    opensuse*|suse|sles|sle) FAMILY=suse; break ;;
    arch|manjaro|endeavouros|garuda|artix|cachyos) FAMILY=arch; break ;;
  esac
done
say "Installing Linux Assistant on ${PRETTY_NAME:-an unknown Linux} (${FAMILY} family)"

case "$FAMILY" in
  debian) PKG_INSTALL="sudo apt-get install -y" ;;
  fedora) PKG_INSTALL="sudo dnf install -y" ;;
  suse)   PKG_INSTALL="sudo zypper --non-interactive install" ;;
  arch)   PKG_INSTALL="sudo pacman -S --needed --noconfirm" ;;
  *)      PKG_INSTALL="" ;;
esac

install_packages() {   # $@ = packages; asks first unless --yes
  [ "$#" -gt 0 ] || return 0
  if [ -z "$PKG_INSTALL" ]; then
    die "Please install these with your package manager, then run ./install.sh again: $*"
  fi
  echo "  Needed system packages: $*"
  echo "  Command: $PKG_INSTALL $*"
  if [ "$YES" != 1 ]; then
    if [ ! -t 0 ]; then die "Run that command yourself (or pass --yes), then run ./install.sh again."; fi
    read -r -p "  Run it now? [y/N] " a
    case "$a" in y|Y|yes) ;; *) die "Install them yourself, then run ./install.sh again." ;; esac
  fi
  [ "$FAMILY" = debian ] && sudo apt-get update -qq
  $PKG_INSTALL "$@"
}

# --- Python 3.11 or newer, with venv support -----------------------------------------------------
find_python() {
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 \
        && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
      command -v "$c"; return 0
    fi
  done
  return 1
}

venv_works() {   # Debian/Ubuntu ship venv without ensurepip unless pythonX.Y-venv is installed
  local tmp; tmp=$(mktemp -d)
  if "$1" -m venv "$tmp/v" >/dev/null 2>&1; then rm -rf "$tmp"; return 0; fi
  rm -rf "$tmp"; return 1
}

PY=$(find_python || true)
if [ -z "$PY" ]; then
  warn "Python 3.11 or newer was not found."
  case "$FAMILY" in
    debian) install_packages python3.11 python3.11-venv ;;   # e.g. Ubuntu 22.04
    fedora) install_packages python3 ;;
    suse)   install_packages python311 ;;                    # Leap; Tumbleweed already has 3.11+
    arch)   install_packages python ;;
    *)      install_packages python3 ;;
  esac
  PY=$(find_python) || die "Still no Python 3.11+. Install it, then run ./install.sh again."
fi
if ! venv_works "$PY"; then
  ver=$("$PY" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
  case "$FAMILY" in
    debian) install_packages "python${ver}-venv" ;;
    *)      install_packages python3-virtualenv ;;
  esac
  venv_works "$PY" || die "$PY cannot create virtual environments."
fi
ok "Python: $PY ($("$PY" --version 2>&1))"

# --- Voice needs ffmpeg plus a recorder/player ---------------------------------------------------
if [ "$VOICE" = 1 ]; then
  missing=()
  command -v ffmpeg >/dev/null || case "$FAMILY" in
    fedora) missing+=(ffmpeg-free) ;; *) missing+=(ffmpeg) ;; esac
  if ! command -v pw-record >/dev/null && ! command -v arecord >/dev/null; then
    case "$FAMILY" in
      debian) missing+=(pipewire-bin) ;; fedora) missing+=(pipewire-utils) ;;
      suse) missing+=(pipewire-tools) ;; arch) missing+=(pipewire) ;; *) missing+=(alsa-utils) ;;
    esac
  fi
  command -v curl >/dev/null || missing+=(curl)
  install_packages "${missing[@]+"${missing[@]}"}"
  ok "Voice tools: ffmpeg, $(command -v pw-record >/dev/null && echo pw-record || echo arecord)"
fi

# --- Virtual environment and Python packages -----------------------------------------------------
say "Setting up the Python environment in .venv"
if [ -x .venv/bin/python ] && ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
  warn "Existing .venv uses an old Python; recreating it"; rm -rf .venv
fi
[ -x .venv/bin/python ] || "$PY" -m venv .venv
export PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONWARNINGS=ignore   # keep the output readable
.venv/bin/python -m pip install --quiet --upgrade pip
if [ "$LOCKED" = 1 ]; then
  .venv/bin/pip install --quiet -r requirements-lock.txt
  .venv/bin/pip install --quiet --no-deps -e .
elif [ "$VOICE" = 1 ]; then
  .venv/bin/pip install --quiet -e ".[voice]"
else
  .venv/bin/pip install --quiet -e .
fi
.venv/bin/linux-assistant --help >/dev/null || die "The install finished but the program does not start."
ok "Python packages installed"

# --- Voice model files ---------------------------------------------------------------------------
if [ "$VOICE" = 1 ]; then
  say "Downloading the Piper voice (about 60 MB)"
  mkdir -p models/piper
  base="https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium"
  for f in en_US-lessac-medium.onnx en_US-lessac-medium.onnx.json; do
    if [ ! -s "models/piper/$f" ]; then
      curl -fL --retry 3 -o "models/piper/$f.part" "$base/$f"
      mv "models/piper/$f.part" "models/piper/$f"
    fi
  done
  ok "Voice files in models/piper (speech recognition downloads itself on first use)"
fi

# --- Launcher ------------------------------------------------------------------------------------
if [ "$LAUNCHER" = 1 ]; then
  mkdir -p "$HOME/.local/bin"
  if [ -e "$LAUNCHER_PATH" ] && [ ! -L "$LAUNCHER_PATH" ]; then
    warn "$LAUNCHER_PATH exists and is not ours; left alone"
  else
    ln -sfn "$PROJECT/.venv/bin/linux-assistant" "$LAUNCHER_PATH"
    ok "Command: linux-assistant ($LAUNCHER_PATH)"
    case ":$PATH:" in
      *":$HOME/.local/bin:"*) ;;
      *) warn "$HOME/.local/bin is not on your PATH. Add this line to ~/.bashrc, then open a new terminal:"
         echo "      export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
    esac
  fi
fi

# --- Models: guided setup ------------------------------------------------------------------------
cmd="linux-assistant"; [ "$LAUNCHER" = 1 ] || cmd="$PROJECT/.venv/bin/linux-assistant"
command -v pkexec >/dev/null 2>&1 || warn "pkexec (polkit) not found: admin tasks will give you commands to run yourself"
echo
if [ "$SETUP" = 1 ] && [ -t 0 ] && [ -t 1 ]; then
  say "Installed. Now let's set up the AI models."
  "$PROJECT/.venv/bin/linux-assistant" --setup || warn "Setup didn't finish. Run it again any time:  $cmd --setup"
else
  say "Installed. Next, set up the AI models (a local model and/or a cloud API key):"
  echo "      $cmd --setup"
  echo
  echo "  Start:   $cmd            (terminal)"
  echo "           $cmd --web      (browser UI)"
  echo "  Guide:   docs/USAGE.md   Safety: docs/SAFETY.md"
fi
