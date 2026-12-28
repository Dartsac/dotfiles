#!/bin/sh
# The dependencies of every package the standalone check covers, on CI's macOS
# machine (.github/workflows/standalone.yml), as Homebrew installs them. Add a
# package's dependencies here when its check is added.
#
#   .tests/macos-deps.sh --key       a name for exactly what Homebrew would
#                                    install now: another version of any of it,
#                                    or another machine image, has another name
#   .tests/macos-deps.sh <archive>   unpack the archive where there is one, or
#                                    install with Homebrew and write it
#
# Homebrew takes over a minute to install what an archive holds in seconds, so
# CI keeps the archive under that name. It holds each file the installs wrote,
# links and Karabiner's own folder included, and unpacks over the machine's
# files as root: only a CI machine is given it.
set -eu
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "macos-deps.sh: for a CI machine only; it writes over /" >&2; exit 2; }
formulae="stow direnv eza fish tmux fzf zoxide lazygit git neovim ripgrep tree-sitter-cli"
# A cask's files are in none of Homebrew's folders: the archive has its app and
# its fonts. Name any other place they go in `folders` below.
casks="ghostty font-hack-nerd-font karabiner-elements"

if [ "$1" = --key ]; then
	info=$(mktemp -d)
	# Each on a line of its own: a failure inside another command would pass
	# unseen, and the name would then leave out what it was to cover.
	# shellcheck disable=SC2086
	needed=$(brew deps --union $formulae)
	# shellcheck disable=SC2086
	brew info --json=v2 --formula $formulae $needed >"$info/formulae"
	# shellcheck disable=SC2086
	brew info --json=v2 --cask $casks >"$info/casks"
	/usr/bin/python3 - "$info/formulae" "$info/casks" "$0" <<'PYTHON'
import hashlib, json, os, sys, uuid
formulae, casks = (json.load(open(path)) for path in sys.argv[1:3])
# This script too: it says what is installed and what an archive holds.
named = [open(sys.argv[3]).read()]
# What has no checksum can change unseen: then something never named before
# joins in, so the name finds no archive.
for formula in sorted(formulae["formulae"], key=lambda f: f["name"]):
    files = ((formula.get("bottle") or {}).get("stable") or {}).get("files") or {}
    named += [formula["name"], *(f"{system} {files[system]['sha256']}" for system in sorted(files))]
    if not files:
        named.append(str(uuid.uuid4()))
for cask in sorted(casks["casks"], key=lambda c: c["token"]):
    named += [cask["token"], cask["version"], cask["sha256"]]
    if cask["sha256"] == "no_check":
        named.append(str(uuid.uuid4()))
digest = hashlib.sha256("\n".join(named).encode()).hexdigest()[:32]
print("homebrew", os.environ["ImageOS"], os.environ["ImageVersion"], digest, sep="-")
PYTHON
	exit
fi

# The tests give a folder of their own to stand for the machine's /.
root=${MACOS_DEPS_ROOT:-/}
archive=$1
if [ -f "$archive" ]; then
	# -U: where an install made a folder of what was a link to one, the link goes.
	sudo tar -xpUf "$archive" -C "$root"
	exit
fi
started=$(mktemp)
# shellcheck disable=SC2086
brew install $formulae
# shellcheck disable=SC2086
brew install --cask $casks
# By the time each file was written here (-cnewer): a bottle's files keep the
# times they were built at. Of /Applications, only the apps that are new: the
# machine's Xcodes are there, and looking through them takes longer than the
# installs.
cd "$root"
apps=$(find Applications -mindepth 1 -maxdepth 1 -cnewer "$started")
folders="opt/homebrew
$apps
Library/Application Support/org.pqrs
${HOME#"$root"}/Library/Fonts"
echo "$folders" | while IFS= read -r folder; do
	sudo find "$folder" \( -path opt/homebrew/Library -o -path opt/homebrew/.git -o -path opt/homebrew/var/homebrew/locks \) -prune -o \
		-cnewer "$started" \( -type f -o -type l -o -type d \) -print0
done >"$started.files"
sudo tar --null --no-recursion -cf "$archive" -T "$started.files"
sudo chown "$(id -u)" "$archive"
