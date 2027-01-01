#!/usr/bin/env python3
"""The standalone check: each package works alone on a fresh machine.

  python3 .tests/standalone.py              check every package below
  python3 .tests/standalone.py eza ...      check the named packages
  python3 .tests/standalone.py --list       name the packages it checks

For each package it copies this working tree as a fresh clone would see it
(tracked and untracked files, not ignored ones), makes an empty home
directory, runs `./install <package>` with a clean environment whose PATH
holds the system tools, stow, and only the package's declared dependencies,
then starts the tool non-interactively (a full-screen tool, such as lazygit,
or an interactive shell, in a terminal of its own, where the check types the
keys that quit it). Any exit status other than 0, and any error output,
fails the check.

Then, for each declared dependency, it runs `./install <package>` again into
another empty home without that dependency on PATH, and checks that ./install
names it with its hint for this platform and still stows the package. A
font dependency is likewise linked into, or left out of, the home's own font
folder. A command an app keeps in a folder of its own (a manifest's also_in,
such as /Applications/Ghostty.app) cannot be left out: that run is skipped
for it, and the package's line says so. A tool the check cannot start
(Karabiner, which would take this machine's keyboard) is checked another way,
and the package's line says that too.

Several packages are checked AT_ONCE at a time, each in a process and a copy
of the clone of its own, and each package's lines are printed as it ends.

A package with optional dependencies may also be started on a machine that
has only its required ones: the tool must still start cleanly.

Where the owner puts Dracula PRO over the free theme (ghostty, tmux, fish's
Tide, nvim), the check then runs theme-sync with a made-up theme package
(synthetic_theme.py), and the tool must show its colors.

The dependencies must be installed where this runs: commands are taken from
PATH or from where their app keeps them, and fonts from this user's own font
folder.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
from importlib.machinery import SourceFileLoader
import importlib.util
import json
import os
import platform
import pty
import re
import select
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

import synthetic_theme

REPO = Path(__file__).resolve().parents[1]
MANIFEST = "README.package.json"
PLATFORM = {"Darwin": "macos", "Linux": "linux"}[platform.system()]
# Loading ./install must not leave its bytecode in __pycache__ at the
# repository's root: a folder there that is not hidden is a package to `stow */`.
sys.dont_write_bytecode = True


def load_install():
    """./install as a module: how it names a dependency and finds a font."""
    loader = SourceFileLoader("install", str(REPO / "install"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


INSTALL = load_install()
SYSTEM_PATH = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
COLOR_CODE = re.compile(r"\x1b\[[0-9;]*m")
# direnv reports each file and `use` it loads as error output. Some versions
# (2.37.1) print these even when DIRENV_LOG_FORMAT is empty, so they are
# expected rather than silenced.
DIRENV_REPORTS = re.compile(r"direnv: (loading|using|export) ")
# How many packages are checked at once, and the one that is among the first:
# nvim's check takes about as long as all the others together, so two at a time
# end with it. More would only take processor time from its parser builds, and from
# the checks that wait for a screen (TERMINAL_TIMEOUT).
AT_ONCE = 2
LONGEST = "nvim"
# How long a command may run when its check names no time of its own. One that
# hangs then fails, and says what it left running, instead of stopping the run.
RUN_TIMEOUT = 120
# run_in_terminal: the terminal's rows and columns, how long without output
# means the tool has finished drawing, and how long it may run in all.
TERMINAL_SIZE = (40, 160)
TERMINAL_QUIET = 1.5
TERMINAL_TIMEOUT = 20
# What a tool writes to a terminal besides text: colors, cursor moves, modes,
# and queries and titles (OSC and DCS strings, which end in BEL or ESC \).
TERMINAL_CODE = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|[\]P][^\x07\x1b]*(\x07|\x1b\\)|[()][0-9A-B]|[=>])")
# A full-screen tool asks the terminal to report mouse clicks with the first,
# and draws white text with the second.
MOUSE_REPORTING_ON = "\x1b[?1000h"
WHITE_TEXT = "\x1b[37m"
# What any terminal answers, and the check's terminal too: a Primary Device
# Attributes query (as a VT220 would) and a cursor position query (the top
# left corner). fish 4 asks both as it starts and waits up to 10 seconds for
# the first answer, then warns as error output.
TERMINAL_REPLIES = [(re.compile(rb"\x1b\[0?c"), b"\x1b[?62;22c"), (re.compile(rb"\x1b\[6n"), b"\x1b[1;1R")]
# Where Homebrew installs itself: Apple Silicon, Intel Macs, Linux.
HOMEBREW_PREFIXES = ["/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew"]
# The made-up Dracula PRO's colors, in the variant theme-sync uses when
# nothing names another.
MADE_UP_PRO = synthetic_theme.PALETTES["pro"]


def rgb(color):
    """#50fa7b -> 80;250;123, as a terminal that shows 24-bit color is sent it."""
    return ";".join(str(channel) for channel in bytes.fromhex(color[1:]))


def prompt_character(color, what):
    """Tide's prompt character in `color`, as fish draws it in a terminal
    that shows 24-bit color."""
    return re.compile(f"\x1b\\[38;2;{rgb(color)}m[^\x1b]*❯".encode()), f"Tide prompt character in {what}"


def current_window(color, what):
    """tmux's status line with the current window in `color`, as tmux draws
    it in a terminal that shows 24-bit color."""
    return re.compile(f"\x1b\\[(?:[0-9;]*;)?48;2;{rgb(color)}m".encode()), f"status line with the current window in {what}"


DRACULA_PROMPT_CHARACTER = prompt_character("#50fa7b", "Dracula green")
PRO_PROMPT_CHARACTER = prompt_character(MADE_UP_PRO["green"], "the made-up Dracula PRO's green")
# The commands that act on tmux (or herdr, the owner's multiplexer).
MULTIPLEXER_SHORTCUTS = ["ke", "ks", "tls", "a", "d", "dev", "sessionizer"]
# nvim-treesitter reports each step of a parser install as error output
# ("[nvim-treesitter/install/lua]: Compiling parser"); its errors read
# "[nvim-treesitter/install/lua] error: ..." and are not matched.
TREESITTER_REPORTS = re.compile(r"\[nvim-treesitter(/install/[\w-]+)?\]: ")
# vim-searchindex maps * and # with `silent! map <unique>`, which meets
# Neovim's own visual * and # mappings. Nothing is shown and nothing is
# broken, but v:errmsg keeps the message.
SEARCHINDEX_MAPPING = re.compile(r"E227: Mapping already exists for [#*]$")
# The plugins tmux.conf lists, by the folder TPM installs each into.
TMUX_PLUGINS = ["tpm", "tmux-sensible", "tmux-yank", "tmux-pane-clarity", "tmux-resurrect", "tmux-continuum"]
DRACULA_CURRENT_WINDOW = current_window("#bd93f9", "Dracula purple")
# tmux's Dracula PRO colors the current window orange.
PRO_CURRENT_WINDOW = current_window(MADE_UP_PRO["orange"], "the made-up Dracula PRO's orange")
# Ghostty's built-in free Dracula theme, by the background it sets.
DRACULA_BACKGROUND = "#282a36"
# Inactive pane borders in the free Dracula theme's comment color.
DRACULA_PANE_BORDER = "fg=#6272a4"
# The current window in grey, as the check's local override colors it.
OVERRIDDEN_CURRENT_WINDOW = current_window("#808080", "the local override's grey")
# The active pane's border in grey, as the check's local override colors it
# after theme-sync's Dracula PRO has colored it too.
OVERRIDDEN_ACTIVE_BORDER = "fg=#808080"
# Karabiner-Elements' profile, which it rewrites itself, and the folder its
# rule importer (Complex Modifications, Add predefined rule) reads.
KARABINER_FOLDER = ".config/karabiner"
KARABINER_PROFILE = f"{KARABINER_FOLDER}/karabiner.json"
KARABINER_RULES = f"{KARABINER_FOLDER}/assets/complex_modifications"
# What opens a folder in the file manager on each platform. On Debian and
# Ubuntu `open` is openvt, which starts a program on a new virtual console.
FOLDER_OPENERS = {"macos": "open", "linux": "xdg-open"}
# prefix o runs its opener in the background: how long it may take to start,
# and then how long a second opener has to show itself.
OPENER_TIMEOUT = 5
OPENER_QUIET = 0.5
# tmux's first start clones the plugin manager and every plugin before it
# answers.
TMUX_FIRST_START_TIMEOUT = 300
TMUX_START_TIMEOUT = 60
# Neovim's first start clones every plugin and builds every parser; a later
# start only loads them.
NVIM_FIRST_START_TIMEOUT = 900
NVIM_START_TIMEOUT = 60
# Runs in Neovim once it has started (check_nvim). It finishes startup as a
# terminal would (a headless Neovim has no UIEnter, so lazy.nvim's VeryLazy
# plugins never load on their own), on a first start waits for
# nvim-treesitter's summary of its parser install, opens the Markdown note
# $NVIM_CHECK_NOTE, and writes what it finds to $NVIM_CHECK_REPORT.
NVIM_PROBE = r"""
local function probe()
	local function messages()
		return vim.fn.execute("messages")
	end
	local report = {}
	vim.api.nvim_exec_autocmds("UIEnter", {})
	report.very_lazy = vim.wait(30000, function()
		return vim.g.did_very_lazy == true
	end, 50)
	-- The install starts as nvim-treesitter loads; wait for its summary only once
	-- it has begun.
	local started = vim.env.NVIM_CHECK_PARSERS_MS and report.very_lazy and vim.wait(tonumber(vim.env.NVIM_CHECK_START_MS), function()
		return messages():find("[nvim-treesitter/install/", 1, true) ~= nil
	end, 500)
	if started then
		vim.wait(tonumber(vim.env.NVIM_CHECK_PARSERS_MS), function()
			return messages():find("Installed %d+/%d+ languages") ~= nil
		end, 500)
	end
	local installed, total = messages():match("Installed (%d+)/(%d+) languages")
	report.parsers_installed, report.parsers_total = tonumber(installed) or 0, tonumber(total) or 0
	report.python_parser = vim.treesitter.language.add("python") == true
	report.colors_name = vim.g.colors_name or vim.NIL

	local plugins = require("lazy.core.config").plugins
	local has_errors = require("lazy.core.plugin").has_errors
	report.missing, report.failed, report.loaded = {}, {}, {}
	for name, plugin in pairs(plugins) do
		if not plugin._.installed then
			table.insert(report.missing, name)
		end
		if has_errors(plugin) then
			table.insert(report.failed, name)
		end
		if plugin._.loaded then
			table.insert(report.loaded, name)
		end
	end

	vim.cmd.edit(vim.fn.fnameescape(vim.env.NVIM_CHECK_NOTE))
	vim.wait(2000) -- for anything opening the note starts later to report
	report.obsidian_loaded = plugins["obsidian.nvim"]._.loaded ~= nil
	report.vault_keys = vim.fn.maparg("<leader>dn", "n") ~= ""

	report.errmsg = vim.v.errmsg
	report.messages = messages()
	local file = assert(io.open(vim.env.NVIM_CHECK_REPORT, "w"))
	file:write(vim.json.encode(report))
	file:close()
end

-- A probe that fails must still end Neovim, with a status the check sees.
local ok, err = xpcall(probe, debug.traceback)
if not ok then
	io.stderr:write("probe: " .. err .. "\n")
	vim.cmd("cquit! 3")
end
vim.cmd("qall!")
"""


class Failed(Exception):
    pass


def fail_unless_clean(what, status, output, error_output, reports=None):
    """Fail on a non-zero exit status or any error output, apart from the
    lines `reports` matches."""
    lines = COLOR_CODE.sub("", error_output).splitlines()
    errors = [line for line in lines if line.strip() and not (reports and reports.match(line))]
    if status != 0 or errors:
        raise Failed(f"{what}: exit {status}\n{output}{error_output}".rstrip())


def still_running(pid, home):
    """The command lines of what a command that ran out of time has left
    running: process `pid` and everything it started, and everything started
    from the machine's `home`. A server the command started, such as tmux's,
    is no child of it, but its command line or one below it names a file
    there. Empty where there is no ps."""
    try:
        listed = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,args="], capture_output=True, text=True).stdout
    except OSError:
        return []
    processes = {}
    for line in listed.splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3:
            processes[int(fields[0])] = (int(fields[1]), fields[2])
    found = {p for p, (_, command) in processes.items() if p == pid or home in command}
    while True:
        children = {p for p, (parent, _) in processes.items() if parent in found} - found
        if not children:
            return [processes[p][1][:300] for p in sorted(found)]
        found |= children


def run_to_end(args, env, cwd, what, timeout):
    """Run a command; fail when it runs longer than `timeout` seconds, naming
    what is still running then. Return its exit status, its output and its
    error output."""
    with subprocess.Popen(args, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as process:
        try:
            output, error_output = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as expired:
            running = still_running(process.pid, env.get("HOME") or str(cwd))  # before the kill orphans its children
            process.kill()
            # What it had written so far: text or bytes, depending on the Python.
            written = [text if isinstance(text, str) else (text or b"").decode(errors="replace")
                       for text in (expired.stdout, expired.stderr)]
            lines = [f"{what}: still running after {timeout}s", "".join(w[-3000:] for w in written).rstrip(),
                     *(f"  running: {command}" for command in running)]
            raise Failed("\n".join(line for line in lines if line))
    return process.returncode, output, error_output


def run(args, env, cwd, what, reports=None, timeout=RUN_TIMEOUT):
    """Run a command; fail on a non-zero exit or any error output, or when it
    runs longer than `timeout` seconds. A tool that reports its normal
    progress as error output names those lines in `reports`."""
    status, output, error_output = run_to_end(args, env, cwd, what, timeout)
    fail_unless_clean(what, status, output, error_output, reports)
    return output


def run_in_terminal(args, env, cwd, what, keys, wait_for=None):
    """Run a full-screen tool in a terminal of its own: once it has drawn its
    screen and gone quiet, type `keys`, which must make it exit. A tool that
    goes quiet before its screen is complete (fish draws Tide's prompt once a
    background job has worked it out) names in `wait_for` what the screen must
    hold first: a pattern and what it stands for. The terminal answers the
    queries in TERMINAL_REPLIES. Fail on a non-zero exit, any error output, or
    a screen that never holds it, also when the tool exits before; return what
    it drew on the terminal."""
    leader, follower = pty.openpty()
    fcntl.ioctl(follower, termios.TIOCSWINSZ, struct.pack("HHHH", *TERMINAL_SIZE, 0, 0))

    def own_terminal():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    drawn, typed = b"", False
    answered = [0] * len(TERMINAL_REPLIES)
    deadline = time.monotonic() + TERMINAL_TIMEOUT
    # Error output goes to a file, apart from the screen. A file never fills
    # up and blocks the tool, as an unread pipe would.
    with tempfile.TemporaryFile() as error_file:
        process = subprocess.Popen(args, env=env, cwd=cwd, stdin=follower, stdout=follower, stderr=error_file,
                                   preexec_fn=own_terminal)
        os.close(follower)
        try:
            while process.poll() is None and time.monotonic() < deadline:
                ready, _, _ = select.select([leader], [], [], TERMINAL_QUIET)
                if ready:
                    try:
                        drawn += os.read(leader, 65536)
                    except OSError:  # the tool closed the terminal
                        break
                    for i, (query, reply) in enumerate(TERMINAL_REPLIES):
                        asked = len(query.findall(drawn))
                        if asked > answered[i]:
                            os.write(leader, reply * (asked - answered[i]))
                            answered[i] = asked
                elif drawn and not typed and (wait_for is None or wait_for[0].search(drawn)):
                    os.write(leader, keys)
                    typed = True
            status = process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            status = None
        finally:
            os.close(leader)
        error_file.seek(0)
        error_output = error_file.read().decode(errors="replace")
    screen = drawn.decode(errors="replace")
    text = TERMINAL_CODE.sub("", screen)
    if status is None and not typed and wait_for:
        raise Failed(f"{what}: no {wait_for[1]} after {TERMINAL_TIMEOUT}s; the terminal showed:\n"
                     f"{text}{error_output}".rstrip())
    if status is None:
        raise Failed(f"{what}: still running after {TERMINAL_TIMEOUT}s\n{text}{error_output}".rstrip())
    fail_unless_clean(what, status, text, error_output)
    if wait_for and not typed:
        raise Failed(f"{what}: exit {status} before the check typed its keys, which wait for the {wait_for[1]}; "
                     f"the terminal showed:\n{text}".rstrip())
    return screen


def run_theme_sync(machine):
    """Run the clone's theme-sync with a made-up Dracula PRO package: it puts
    the theme into the local override of each package stowed here. The
    check's own Python runs it, as it runs ./install."""
    package = machine.root / "dracula-pro-v9"
    if not package.exists():
        synthetic_theme.write_package(package)
    run([sys.executable, "-B", str(machine.clone / "theme-sync")], dict(machine.env, DRACULA_PRO_DIR=str(package)),
        machine.home, "theme-sync with a made-up Dracula PRO package")


# Each check starts the package's tool on the machine and raises Failed when
# it does not start cleanly or ignores the package's config. One that cannot
# start it returns a line that says so, for the package's line.

def check_direnv(machine):
    project = machine.home / "project"
    project.mkdir()
    (project / ".envrc").write_text("use project_bins\n")
    run(["direnv", "allow", str(project)], machine.env, machine.home, "direnv allow", DIRENV_REPORTS)
    path = run(["direnv", "exec", str(project), "sh", "-c", 'printf %s "$PATH"'], machine.env, machine.home,
               "direnv exec", DIRENV_REPORTS)
    tail = path.split(":")[-2:]
    if not (tail[0].endswith("/project/bin") and tail[1].endswith("/project/node_modules/.bin")):
        raise Failed(f"direnv did not load direnvrc's use_project_bins; PATH ends {tail}")


def check_eza(machine):
    folder = machine.home / "listing"
    folder.mkdir()
    (folder / "diagram.puml").write_text("")
    # eza applies theme.yml only when it colors its output.
    listing = run(["eza", "--icons=always", "--color=always", str(folder)], machine.env, machine.home, "eza")
    if "\uf1c1" not in listing:
        raise Failed(f"eza did not read theme.yml: no document icon for diagram.puml in {listing!r}")


def ghostty_settings(machine, what):
    """The settings Ghostty resolves from the config it would start with
    (+show-config: every setting, the theme's colors among them), once
    +validate-config has found no error in it."""
    run(["ghostty", "+validate-config"], machine.env, machine.home, f"{what}: ghostty +validate-config")
    return run(["ghostty", "+show-config"], machine.env, machine.home, f"{what}: ghostty +show-config").splitlines()


def check_ghostty(machine):
    settings = ghostty_settings(machine, "ghostty")
    for expected in ("theme = Dracula", f"background = {DRACULA_BACKGROUND}", "font-family = Hack Nerd Font Mono"):
        if expected not in settings:
            raise Failed(f"Ghostty did not read the package's config: no {expected!r} in +show-config")
    # The owner's own entries live in the local override's example.
    leaked = [s for s in settings if s.startswith("keybind = super+m=") or re.match(r"font-codepoint-map = \S", s)]
    if leaked:
        raise Failed(f"Ghostty's tracked config holds the owner's own entries: {leaked}")

    # A local override that sets again the last setting the tracked config makes.
    override = machine.clone / "ghostty/.config/ghostty/config.local.ghostty"
    override.write_text("keybind = shift+enter=text:local\n")
    try:
        settings = ghostty_settings(machine, "ghostty with a local override")
    finally:
        override.unlink()
    if "keybind = shift+enter=text:local" not in settings:
        shift_enter = [s for s in settings if s.startswith("keybind = shift+enter=")]
        raise Failed(f"Ghostty's config won over its local override: {shift_enter}")

    # Dracula PRO, which theme-sync puts into that local override.
    themes = machine.clone / "ghostty/.config/ghostty/themes"
    override.write_text("keybind = shift+enter=text:local\n")
    try:
        run_theme_sync(machine)
        settings = ghostty_settings(machine, "ghostty after theme-sync")
    finally:
        override.unlink()
        shutil.rmtree(themes, ignore_errors=True)
    for expected in ("theme = Dracula-Pro", f"background = {MADE_UP_PRO['background']}", "keybind = shift+enter=text:local"):
        if expected not in settings:
            raise Failed(f"Ghostty after theme-sync: no {expected!r} in +show-config")


def check_fish_first_start(machine, what, env, prompt=DRACULA_PROMPT_CHARACTER, name=None):
    """Start fish as a terminal does, an interactive login shell, on a day
    it greets the user; once Tide's prompt is drawn (`prompt`: in free
    Dracula colors), type `exit`. Fail on any error output, a prompt that
    never comes, or a greeting without the user's name (or `name`)."""
    (machine.home / ".config/fish/fish_greeting_last_run").write_text("2000-01-01\n")
    # Without this folder, fish's first start reads the man pages into
    # completions in a process it leaves running, which on a busy machine is
    # still writing there as the check removes the machine. Those completions
    # are fish's own, not the package's.
    (machine.home / ".cache/fish/generated_completions").mkdir(parents=True, exist_ok=True)
    terminal = dict(env, TERM="xterm-256color", COLORTERM="truecolor")
    screen = run_in_terminal(["fish", "--login"], terminal, machine.home, what, keys=b"exit\r", wait_for=prompt)
    text = TERMINAL_CODE.sub("", screen)
    greeting = f"hello, {name or env['USER']}"
    if greeting not in text:
        raise Failed(f"{what}: the greeting does not say {greeting!r}; the terminal showed:\n{text}".rstrip())


def forgetting_fish_state(check):
    """fish keeps its settings (Tide's among them) and the greeting's date in
    ~/.config/fish, which is the clone: remove what a check left there, so the
    next machine starts fresh."""
    def checked(machine):
        folder = machine.clone / "fish/.config/fish"
        before = set(folder.rglob("*"))
        try:
            check(machine)
        finally:
            for path in sorted(set(folder.rglob("*")) - before, reverse=True):
                if path.is_dir() and not path.is_symlink():
                    path.rmdir()
                else:
                    path.unlink()
    return checked


def fail_unless_only_says(args, env, cwd, expected, what, succeeds=False, timeout=RUN_TIMEOUT):
    """Run `args`. It must fail (or, with `succeeds`, exit 0) within `timeout`
    seconds, saying one line of error output that holds `expected`, and
    nothing else."""
    status, output, error_output = run_to_end(args, env, cwd, what, timeout)
    lines = error_output.strip().splitlines()
    if (status == 0) != succeeds or output or len(lines) != 1 or expected not in lines[0]:
        raise Failed(f"{what}: exit {status}; expected one line holding {expected!r}\n"
                     f"{output}{error_output}".rstrip())


def fail_unless_fish_only_says(machine, env, command, expected, what):
    """Run `command` in an interactive fish. It must fail, saying one line of
    error output that holds `expected`, and nothing else. Not a login shell:
    on macOS a login fish adds the real /usr/local/bin and /usr/bin
    (/etc/paths) to PATH, and a command run here must find only the machine's
    own tools."""
    fail_unless_only_says(["fish", "--interactive", "--command", command], env, machine.home, expected, what)


@forgetting_fish_state
def check_fish(machine):
    check_fish_first_start(machine, "fish's first start", machine.env)
    output = run(["fish", "--login", "--interactive", "--command",
                  "printf 'brew=%s\\n' (command -s brew); functions ls | string match -q '*eza *'; and echo ls=eza; "
                  "set -q VIRTUAL_ENV_DISABLE_PROMPT; and echo virtualenv=tide; true"],
                 machine.env, machine.home, "fish --login --interactive")
    homebrew = next((p for p in HOMEBREW_PREFIXES if os.access(f"{p}/bin/brew", os.X_OK)), None)
    if homebrew and f"brew={homebrew}/bin/brew" not in output.splitlines():
        raise Failed(f"fish did not put Homebrew ({homebrew}) on PATH:\n{output}".rstrip())
    if "ls=eza" not in output.splitlines():
        raise Failed("fish did not alias ls to eza with eza installed")
    # Otherwise a Python virtualenv puts its own name before Tide's prompt,
    # which already shows it.
    if "virtualenv=tide" not in output.splitlines():
        raise Failed("fish's first start did not leave a virtualenv's name to Tide (VIRTUAL_ENV_DISABLE_PROMPT)")
    # tmux is installed, but its package, which holds the sessionizer, is not stowed.
    fail_unless_fish_only_says(machine, machine.env, "sessionizer", "stow the tmux package",
                               "fish's sessionizer with tmux but not the tmux package")

    # Tide's colors in Dracula PRO, which theme-sync puts into the local
    # override beside the name it holds for the greeting.
    (machine.home / ".config/fish/config-local.fish").write_text("set -g greeting_name owner\n")
    run_theme_sync(machine)
    check_fish_first_start(machine, "fish after theme-sync", machine.env, prompt=PRO_PROMPT_CHARACTER, name="owner")


@forgetting_fish_state
def check_fish_with_required_only(machine):
    """Without tmux, herdr or Homebrew (HOMEBREW_PREFIX, which fish takes
    from its environment as a nested shell would, names a folder without it,
    so no Homebrew tool joins PATH), nor the optional tools: fish starts
    cleanly, and each multiplexer shortcut says in one line that no
    multiplexer is installed."""
    env = dict(machine.env, HOMEBREW_PREFIX=str(machine.root / "no-homebrew"))
    check_fish_first_start(machine, "fish's first start with only fish", env)
    for shortcut in MULTIPLEXER_SHORTCUTS:
        fail_unless_fish_only_says(machine, env, shortcut, "no multiplexer installed",
                                   f"fish's {shortcut} without tmux or herdr")


def fail_unless_rules_importable(env, home, what):
    """The rules Karabiner's importer offers are the files in
    ~/.config/karabiner/assets/complex_modifications: karabiner_cli must find
    each one valid. Return their names."""
    files = sorted((home / KARABINER_RULES).glob("*.json"))
    if not files:
        raise Failed(f"{what}: no rules in ~/{KARABINER_RULES} for Karabiner's importer")
    linted = run(["karabiner_cli", "--lint-complex-modifications", *map(str, files)], env, home,
                 f"{what}: karabiner_cli --lint-complex-modifications")
    if linted.splitlines() != [f"{file}: ok" for file in files]:
        raise Failed(f"{what}: karabiner_cli did not find each rule file valid:\n{linted}".rstrip())
    return [file.name for file in files]


def check_karabiner(machine):
    """The package ships rules for Karabiner's importer and no profile: an
    adopter's own profile stays as it was. Karabiner itself never starts here,
    which the package's line says: it would take this machine's keyboard."""
    shipped = fail_unless_rules_importable(machine.env, machine.home, "karabiner")
    if (machine.home / KARABINER_PROFILE).exists():
        raise Failed(f"./install karabiner created ~/{KARABINER_PROFILE} in an empty home")
    # Karabiner writes its profile and imports a rule into that folder: they
    # belong to the home, not to the clone.
    if (machine.home / KARABINER_FOLDER).is_symlink():
        raise Failed(f"./install karabiner linked ~/{KARABINER_FOLDER} into the clone, where Karabiner would "
                     "write the profile")

    # A home where Karabiner already runs: its profile, and a rule imported earlier.
    home = machine.root / "home-with-karabiner"
    env = dict(machine.env, HOME=str(home))
    profile, own_rule = home / KARABINER_PROFILE, home / KARABINER_RULES / "own.json"
    own_rule.parent.mkdir(parents=True)
    own_profile = '{"profiles": [{"name": "Mine", "selected": true}]}\n'
    profile.write_text(own_profile)
    shutil.copy2(machine.home / KARABINER_RULES / shipped[0], own_rule)
    what = "./install karabiner beside an adopter's own profile"
    run(machine.install_command("karabiner"), env, home, what)
    if profile.is_symlink() or profile.read_text() != own_profile:
        raise Failed(f"{what} replaced the profile ~/{KARABINER_PROFILE}")
    importable = fail_unless_rules_importable(env, home, what)
    if importable != sorted([*shipped, own_rule.name]):
        raise Failed(f"{what}: the importer offers {importable}, not the package's {shipped} and the adopter's own")
    return ["not started: Karabiner, which would take this machine's keyboard; karabiner_cli validated the rules"]


def check_lazygit(machine):
    config = machine.home / ".config/lazygit"
    folder = run(["lazygit", "--print-config-dir"], machine.env, machine.home, "lazygit --print-config-dir")
    if folder.strip() != str(config):
        raise Failed(f"lazygit reads its config from {folder.strip()}, not {config}")
    project = machine.home / "project"
    project.mkdir()
    run(["git", "init", "-q", str(project)], machine.env, machine.home, "git init")

    def package_files():
        return set(machine.clone.glob("lazygit/**/*"))

    stowed = package_files()
    terminal = dict(machine.env, TERM="xterm-256color")
    screen = run_in_terminal(["lazygit"], terminal, project, "lazygit", keys=b"q")
    # config.yml leaves the mouse to the terminal and draws text in white.
    # Without it lazygit turns mouse reporting on and uses the terminal's own
    # text color.
    if MOUSE_REPORTING_ON in screen:
        raise Failed("lazygit ignored config.yml: it turned on mouse reporting (gui.mouseEvents: false)")
    if WHITE_TEXT not in screen:
        raise Failed("lazygit ignored config.yml: no white text (gui.theme.defaultFgColor: white)")
    # A lazygit that kept its state beside its config would write it through
    # the stowed link into the clone.
    written = sorted(package_files() - stowed)
    if written:
        raise Failed(f"lazygit wrote into the clone: {[str(p.relative_to(machine.clone)) for p in written]}")


def start_nvim(machine, what, note, first_start=False, builds_parsers=False, colorscheme="dracula"):
    """Start Neovim with NVIM_PROBE, which opens `note`; fail on any error it
    reports, or on a colorscheme other than `colorscheme` (the free Dracula
    theme's). A first start installs every plugin, and where the machine can
    build Treesitter parsers, the probe waits for them. Return the probe's
    report."""
    probe, report_file = machine.root / "probe.lua", machine.root / "report.json"
    probe.write_text(NVIM_PROBE)
    env = dict(machine.env, NVIM_CHECK_REPORT=str(report_file), NVIM_CHECK_NOTE=str(note))
    timeout = NVIM_FIRST_START_TIMEOUT if first_start else NVIM_START_TIMEOUT
    if builds_parsers:
        env["NVIM_CHECK_START_MS"] = str(NVIM_START_TIMEOUT * 1000)
        env["NVIM_CHECK_PARSERS_MS"] = str((NVIM_FIRST_START_TIMEOUT - NVIM_START_TIMEOUT) * 1000)
    run(["nvim", "--headless", "-c", f"lua vim.schedule(function() dofile([[{probe}]]) end)"], env, machine.home,
        what, TREESITTER_REPORTS, timeout=timeout)
    report = json.loads(report_file.read_text())
    errors = [line for line in report["messages"].splitlines() if re.search(r"\bE\d+:|[Ee]rror", line)]
    errmsg = "" if SEARCHINDEX_MAPPING.match(report["errmsg"]) else report["errmsg"]
    if errmsg or errors:
        raise Failed(f"{what} reported errors:\n" + "\n".join([errmsg, *errors]).strip())
    if report["colors_name"] != colorscheme:
        raise Failed(f"{what}: the colorscheme is {report['colors_name']}, not {colorscheme}")
    return report


def fail_unless_plugins_ready(what, report):
    if report["missing"] or report["failed"]:
        raise Failed(f"{what} did not install {sorted(report['missing'])}; "
                     f"failed to install or build {sorted(report['failed'])}")
    lazy_loaded = {"which-key.nvim", "lualine.nvim", "gitsigns.nvim"}
    if not report["very_lazy"] or not lazy_loaded <= set(report["loaded"]):
        raise Failed(f"{what} did not load its plugins once started: loaded {sorted(report['loaded'])}")


def check_nvim(machine):
    lockfile = machine.clone / "nvim/.config/nvim/lazy-lock.json"
    locked = lockfile.read_text()
    note = machine.home / "note.md"
    note.write_text("# A note\n\nSee [[Elsewhere]].\n")

    report = start_nvim(machine, "nvim's first start", note, first_start=True, builds_parsers=True)
    fail_unless_plugins_ready("nvim's first start", report)
    installed, total = report["parsers_installed"], report["parsers_total"]
    if not total or installed != total or not report["python_parser"]:
        raise Failed(f"nvim's first start did not install every Treesitter parser: installed {installed} of {total}")
    if report["obsidian_loaded"] or report["vault_keys"]:
        raise Failed("nvim set up Obsidian (obsidian.nvim or the vault keys) with no vault configured")
    if lockfile.read_text() != locked:
        raise Failed("nvim's first start changed lazy-lock.json in the clone")

    # A local override that names a vault: a note in it gets obsidian.nvim.
    vault = machine.home / "notes"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "Note.md").write_text("# Note\n")
    override = machine.clone / "nvim/.config/nvim/lua/config/local.lua"
    override.write_text(f"vim.g.obsidian_vault = [[{vault}]]\n")
    try:
        report = start_nvim(machine, "nvim with a local override naming a vault", vault / "Note.md")
    finally:
        override.unlink()
    if not (report["obsidian_loaded"] and report["vault_keys"]):
        raise Failed("nvim ignored the vault the local override names: no obsidian.nvim or vault keys for its note")

    # Dracula PRO, which theme-sync installs, in the variant Ghostty's local
    # override names (Ghostty's package is not stowed here: its folder is the
    # machine's own).
    ghostty = machine.home / ".config/ghostty"
    ghostty.mkdir(parents=True)
    (ghostty / "config.local.ghostty").write_text("theme = Dracula-Van-Helsing\n")
    run_theme_sync(machine)
    start_nvim(machine, "nvim after theme-sync", note, colorscheme="dracula-pro-van-helsing")


def check_nvim_with_required_only(machine):
    """Without ripgrep, curl, the tree-sitter CLI or a C compiler: plugins
    still install, no parser is built, and nothing reports an error."""
    what = "nvim's first start with only its required dependencies"
    note = machine.home / "note.md"
    note.write_text("# A note\n")
    report = start_nvim(machine, what, note, first_start=True)
    fail_unless_plugins_ready(what, report)


def run_tmux(machine, env, *args, what=None, timeout=TMUX_START_TIMEOUT):
    return run(["tmux", *args], env, machine.home, what or f"tmux {args[0]}", timeout=timeout)


def stop_tmux(machine, env):
    """Stop the tmux server and wait until it has gone. kill-server returns
    while the server is still closing its sessions, and a tmux started then
    reaches the old server as it exits: "server exited unexpectedly"."""
    run_tmux(machine, env, "kill-server")
    deadline = time.monotonic() + TMUX_START_TIMEOUT
    while time.monotonic() < deadline:
        listing = subprocess.run(["tmux", "list-sessions"], env=env, cwd=machine.home, stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True)
        if listing.returncode != 0 and re.search("no server running|error connecting", listing.stderr):
            return
        time.sleep(0.1)
    raise Failed(f"tmux's server was still running {TMUX_START_TIMEOUT}s after kill-server")


def fail_unless_extended_keys_off(machine, env, what):
    """tmux.conf's last setting turns extended-keys on; the check's local
    override, sourced after it, turns it off."""
    extended_keys = run_tmux(machine, env, "show-option", "-sv", "extended-keys").strip()
    if extended_keys != "off":
        raise Failed(f"{what}: extended-keys is {extended_keys}, not the local override's off")


def attach_tmux(machine, env, what, wait_for):
    """Attach to the tmux server in a terminal of its own and, once its screen
    holds `wait_for`, detach with the package's prefix (Ctrl-t, then d). tmux
    shows the errors it met loading its config to the first client that
    attaches, in view mode: fail when the pane is left in it."""
    terminal = dict(env, TERM="xterm-256color")
    screen = run_in_terminal(["tmux", "attach"], terminal, machine.home, what, keys=b"\x14d", wait_for=wait_for)
    mode = run_tmux(machine, env, "display-message", "-p", "#{pane_mode}")
    if mode.strip():
        text = "\n".join(line.strip() for line in TERMINAL_CODE.sub("", screen).splitlines() if line.strip())
        raise Failed(f"{what}: tmux showed its pane in {mode.strip()}; the terminal showed:\n{text}")


def fail_unless_prefix_o_opens(machine, env, opener_log):
    """Run prefix o's command as tmux runs a key's, in the pane's folder: it
    must call the platform's folder opener once, on that folder, and nothing
    else. The openers are stubs that note each call in the file `opener_log`."""
    binding = run_tmux(machine, env, "list-keys", "-T", "prefix", "o").strip()
    command = re.sub(r"^bind-key\s+(-r\s+)?-T prefix\s+o\s+", "", binding)
    (machine.root / "prefix-o.conf").write_text(command + "\n")
    run_tmux(machine, env, "source-file", str(machine.root / "prefix-o.conf"), what="tmux's prefix o")
    deadline = time.monotonic() + OPENER_TIMEOUT
    while not opener_log.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    time.sleep(OPENER_QUIET)  # for a second opener it might also run
    calls = opener_log.read_text().splitlines() if opener_log.exists() else []
    expected = f"{FOLDER_OPENERS[PLATFORM]} {machine.home}"
    if calls != [expected]:
        raise Failed(f"tmux's prefix o ({command}) ran {calls}, not {[expected]}")


def fail_unless_session_opens(machine, env, args, cwd, name, folder, what):
    """Run `args` in a terminal: the client must end up in the session
    `name`, which starts in `folder` and names its window as tmux.conf's
    automatic-rename-format does. Then detach."""
    run_in_terminal(args, dict(env, TERM="xterm-256color"), cwd, what, keys=b"\x14d",
                    wait_for=(re.compile(f" {name} ".encode()), f"status line naming the session {name}"))
    path, renamed = run_tmux(machine, env, "display-message", "-p", "-t", f"={name}:",
                             "#{session_path}|#{automatic-rename}").strip().split("|")
    if path != str(folder):
        raise Failed(f"{what}: the session {name} starts in {path!r}, not {folder}")
    if renamed != "1":
        raise Failed(f"{what}: the session {name}'s window has a fixed name, not tmux.conf's automatic one")


def fail_unless_prefix_ctrl_f_offers_projects(machine, env):
    """prefix C-f's popup runs the tmux package's sessionizer. In a home
    without a common code folder it says so in one line and exits; in one
    whose only common code folder is ~/code, it offers that folder's
    subfolders, and the one chosen in fzf (with --filter, which picks
    without a keyboard) becomes the session tmux attaches to. A local
    override lists the projects instead."""
    binding = run_tmux(machine, env, "list-keys", "-T", "prefix", "C-f").strip()
    command = shlex.split(binding)[-1] if binding else ""
    sessionizer = machine.home / ".config/tmux/scripts/sessionizer.py"
    if command != str(sessionizer):
        raise Failed(f"tmux's prefix C-f ({binding!r}) does not run the package's sessionizer {sessionizer}")
    fail_unless_only_says([command], env, machine.home, "no projects",
                          "the sessionizer in a home without code folders", succeeds=True)
    for folder in ("code/alpha", "code/beta", "notes", "work/team/app"):
        (machine.home / folder).mkdir(parents=True)
    offered = run([command, "--list"], env, machine.home, "the sessionizer's list").splitlines()
    expected = [str(machine.home / "code/alpha"), str(machine.home / "code/beta")]
    if offered != expected:
        raise Failed(f"the sessionizer offered {offered} in a home with ~/code, not {expected}")
    code = machine.home / "code"
    fail_unless_session_opens(machine, dict(env, FZF_DEFAULT_OPTS="--exact --filter=code/beta"), [command],
                              machine.home, "beta", code / "beta", "the sessionizer choosing ~/code/beta")
    # fish's Ctrl-f passes its arguments on: `sessionizer .` opens the current folder's session.
    fail_unless_session_opens(machine, env, [command, "."], code / "alpha", "alpha", code / "alpha",
                              "the sessionizer for . in ~/code/alpha")
    # Inside tmux, from the popup, it switches the client to the session. tmux
    # reads a : in a target as the start of a window, and . as a pane: the
    # session's name has neither. The popup takes its environment from tmux's.
    (code / "my.app:v2").mkdir()
    run_tmux(machine, env, "set-environment", "-g", "FZF_DEFAULT_OPTS", "--exact --filter=code/my.app:v2")
    try:
        fail_unless_session_opens(machine, env, ["tmux", "attach", "-t", "=alpha", ";", "display-popup", "-E", command],
                                  machine.home, "my_app_v2", code / "my.app:v2",
                                  "prefix C-f's popup choosing ~/code/my.app:v2")
    finally:
        run_tmux(machine, env, "set-environment", "-gu", "FZF_DEFAULT_OPTS")

    override = machine.clone / "tmux/.config/tmux/projects.local.txt"
    override.write_text("# This machine's projects\n~/notes 0\n~/code\n!~/code/a*\n!~/code/my*\n~/work/* 1\n")
    try:
        offered = run([command, "--list"], env, machine.home, "the sessionizer's list with a local override")
    finally:
        override.unlink()
    expected = [str(machine.home / p) for p in ("code/beta", "notes", "work/team/app")]
    if offered.splitlines() != expected:
        raise Failed(f"the sessionizer offered {offered.splitlines()} with a local override, not {expected}")


def check_tmux(machine):
    """Start a tmux server as a first start does, cloning the plugin manager
    and the plugins: every plugin tmux.conf lists must be installed and
    loaded, and tmux must draw its free Dracula colors without errors and
    open folders with the platform's opener. Then start it again with a local
    override, whose settings must win, and once more after theme-sync has put
    Dracula PRO into that override."""
    # A shell of the machine's own in each pane, not the user's login shell;
    # and in front of the system's tools, an `open` and an `xdg-open` that
    # only note how they were called.
    opener_log, stubs = machine.root / "opener_log", machine.root / "stubs"
    stubs.mkdir()
    for command in FOLDER_OPENERS.values():
        (stubs / command).write_text(f'#!/bin/sh\necho "{command} $*" >> "{opener_log}"\n')
        (stubs / command).chmod(0o755)
    env = dict(machine.env, SHELL="/bin/sh", PATH=os.pathsep.join([str(stubs), machine.env["PATH"]]))

    try:
        run_tmux(machine, env, "new-session", "-d", what="tmux's first start", timeout=TMUX_FIRST_START_TIMEOUT)
        plugins = machine.home / ".config/tmux/plugins"
        missing = [name for name in TMUX_PLUGINS if not (plugins / name).is_dir()]
        if missing:
            raise Failed(f"tmux's first start did not install {missing} into ~/.config/tmux/plugins")
        # TPM binds prefix I as it loads, and tmux-pane-clarity records the
        # folder TPM loaded it from, or the problem it met.
        if not run_tmux(machine, env, "list-keys", "-T", "prefix", "I").strip():
            raise Failed("tmux's first start did not load TPM: no prefix I binding")
        loaded = run_tmux(machine, env, "show-option", "-gqv", "@pane_clarity_dir").strip()
        if loaded != str(plugins / "tmux-pane-clarity"):
            raise Failed(f"tmux's first start did not load its plugins: tmux-pane-clarity loaded from {loaded!r}")
        problem = run_tmux(machine, env, "show-option", "-gqv", "@pane_clarity_error").strip()
        if problem:
            raise Failed(f"tmux-pane-clarity reported a problem on tmux's first start: {problem}")
        # The plugins load last; tmux-pane-clarity sets the border style then.
        border = run_tmux(machine, env, "show-option", "-gv", "pane-border-style").strip()
        if border != DRACULA_PANE_BORDER:
            raise Failed(f"tmux's pane borders are {border!r}, not the free Dracula theme's {DRACULA_PANE_BORDER!r}")
        attach_tmux(machine, env, "tmux attach after its first start", DRACULA_CURRENT_WINDOW)
        fail_unless_prefix_o_opens(machine, env, opener_log)
        fail_unless_prefix_ctrl_f_offers_projects(machine, env)
        stop_tmux(machine, env)

        # A local override that colors the current window grey, and sets
        # again the last setting tmux.conf makes.
        override = machine.clone / "tmux/.config/tmux/tmux.local.conf"
        override.write_text("set -g window-status-current-format '#[bg=#808080] #I #W '\n"
                            "set -s extended-keys off\n")
        try:
            run_tmux(machine, env, "new-session", "-d", what="tmux with a local override")
            attach_tmux(machine, env, "tmux attach with a local override", OVERRIDDEN_CURRENT_WINDOW)
            fail_unless_extended_keys_off(machine, env, "tmux with a local override")
            stop_tmux(machine, env)

            # Dracula PRO, which theme-sync puts into the local override
            # before what it holds: a setting of the override's own, and a
            # color the theme sets too, which the override's line wins.
            override.write_text(f"set -s extended-keys off\nset -g pane-active-border-style '{OVERRIDDEN_ACTIVE_BORDER}'\n")
            run_theme_sync(machine)
            run_tmux(machine, env, "new-session", "-d", what="tmux after theme-sync")
            border = run_tmux(machine, env, "show-option", "-gv", "pane-border-style").strip()
            if border != f"fg={MADE_UP_PRO['comment']}":
                raise Failed(f"tmux's pane borders after theme-sync are {border!r}, not Dracula PRO's comment color")
            attach_tmux(machine, env, "tmux attach after theme-sync", PRO_CURRENT_WINDOW)
            fail_unless_extended_keys_off(machine, env, "tmux after theme-sync")
            active = run_tmux(machine, env, "show-option", "-gv", "pane-active-border-style").strip()
            if active != OVERRIDDEN_ACTIVE_BORDER:
                raise Failed(f"theme-sync's Dracula PRO won over the local override's own color: the active pane's "
                             f"border is {active!r}, not {OVERRIDDEN_ACTIVE_BORDER!r}")
        finally:
            override.unlink()
    finally:
        subprocess.run(["tmux", "kill-server"], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=TMUX_START_TIMEOUT)


def check_tmux_with_required_only(machine):
    """Without fzf, which only the sessionizer uses: in a home with a project
    to offer, the sessionizer says in one line that fzf is missing, and
    fails."""
    (machine.home / "code/alpha").mkdir(parents=True)
    fail_unless_only_says([str(machine.home / ".config/tmux/scripts/sessionizer.py")], machine.env, machine.home,
                          "fzf is not installed", "the sessionizer without fzf")


CHECKS = {"direnv": check_direnv, "eza": check_eza, "fish": check_fish, "ghostty": check_ghostty,
          "karabiner": check_karabiner, "lazygit": check_lazygit, "nvim": check_nvim, "tmux": check_tmux}
# For a package with optional dependencies: its tool on a machine that has
# only the required ones.
REQUIRED_ONLY_CHECKS = {"fish": check_fish_with_required_only, "nvim": check_nvim_with_required_only,
                        "tmux": check_tmux_with_required_only}


def manifests():
    return {p.parent.name: json.loads(p.read_text()) for p in sorted(REPO.glob(f"*/{MANIFEST}"))}


def copy_tree(clone):
    """This working tree as a fresh clone would see it."""
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                            cwd=REPO, check=True, capture_output=True).stdout.decode()
    for name in filter(None, listed.split("\0")):
        source, target = REPO / name, clone / name
        if not source.is_symlink() and not source.exists():
            continue  # deleted but not yet staged
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            os.symlink(os.readlink(source), target)
        else:
            shutil.copy2(source, target)


def link_commands(folder, dependencies):
    """A folder of links to each command dependency, found as ./install finds
    it: on this PATH, or where its app keeps it."""
    folder.mkdir(parents=True)
    for dependency in dependencies:
        found = INSTALL.find_command(dependency)
        if not found:
            raise Failed(f"{dependency['command']} is not installed here, so the check cannot run")
        os.symlink(found, folder / dependency["command"])


def link_fonts(home, families):
    """Links in `home`'s own font folder to each family's files, as this user
    installed them. A font installed for every user is in every machine, so a
    check could not hide it."""
    own = INSTALL.FONT_FOLDERS[PLATFORM][0]
    for family in families:
        found = INSTALL.font_files(family)
        if not found:
            raise Failed(f"{family} is not installed here, so the check cannot run")
        shared = [f for f in found if not f.is_relative_to(Path.home())]
        if shared:
            raise Failed(f"{family} is installed for every user ({shared[0]}), so the check cannot hide it: "
                         f"install it in ~/{own} instead")
        (home / own).mkdir(parents=True, exist_ok=True)
        for file in found:
            os.symlink(file, home / own / file.name)


def system_tools(folder, hidden):
    """A folder of links to the system's tools, except the hidden ones (on Linux
    a package manager installs dependencies among the system tools)."""
    folder.mkdir(parents=True)
    for directory in SYSTEM_PATH:
        if not os.path.isdir(directory):
            continue
        for entry in os.scandir(directory):
            target = folder / entry.name
            if entry.name in hidden or os.path.lexists(target):
                continue
            if os.access(entry.path, os.X_OK) and not entry.is_dir():
                os.symlink(entry.path, target)


class Machine:
    """A fresh machine in a temporary directory: a copy of the clone, an empty
    home, and of the given dependencies (as a manifest lists them) the
    commands on a PATH with the system tools and stow, and the fonts in the
    home's own font folder."""

    def __init__(self, root, clone, dependencies, hidden):
        self.root = root
        self.home = root / "home"
        self.home.mkdir()
        (root / "tmp").mkdir()
        system_tools(root / "system", hidden)
        link_commands(root / "deps", [{"command": "stow"}, *(d for d in dependencies if "command" in d)])
        link_fonts(self.home, [d["font"] for d in dependencies if "font" in d])
        self.clone = clone
        self.env = {
            "HOME": str(self.home),
            "PATH": os.pathsep.join([str(root / "deps"), str(root / "system")]),
            "USER": os.environ.get("USER", "adopter"),
            "LOGNAME": os.environ.get("USER", "adopter"),
            "TMPDIR": str(root / "tmp"),
            # A tmux that a check reaches by mistake talks to a server of the
            # machine's own, never to this user's.
            "TMUX_TMPDIR": str(root / "tmp"),
            # git clones only public repositories here, and never with the
            # user's credentials: a credential helper set outside HOME (the
            # macOS keychain, in Homebrew's or Xcode's gitconfig) would run
            # for a URL that carries a name, and git would ask for one on the
            # terminal. An empty helper, set last, clears every one before it.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": "",
            "GIT_TERMINAL_PROMPT": "0",
        }

    def install_command(self, package):
        """./install, run by the check's own Python: python3 is a dependency a
        package declares (tmux), so a machine has it only for such a package."""
        return [sys.executable, str(self.clone / "install"), package]

    def install(self, package):
        return subprocess.run(self.install_command(package), env=self.env, cwd=self.home,
                              capture_output=True, text=True)

    def links(self):
        """The links in the home directory into the clone: its fonts are links too."""
        return [p for p in self.home.rglob("*") if p.is_symlink() and p.resolve().is_relative_to(self.clone)]


def check(package, manifest, clone, hidden):
    """Check the package; return a line for each step it could not take: a
    check's own, and the run without a dependency it could not take away."""
    dependencies = manifest["dependencies"]
    with tempfile.TemporaryDirectory() as temp:
        machine = Machine(Path(temp).resolve(), clone, dependencies, hidden)
        # With every dependency present, ./install has nothing to report.
        reported = run(machine.install_command(package), machine.env, machine.home, f"./install {package}")
        if reported.strip():
            raise Failed(f"./install {package} reported, with every dependency installed:\n{reported}".rstrip())
        for shared in (".config", "Library", "Library/Application Support"):
            if (machine.home / shared).is_symlink():
                raise Failed(f"./install {package} linked ~/{shared} into the clone")
        unchecked = CHECKS[package](machine) or []

    if package in REQUIRED_ONLY_CHECKS:
        required = [d for d in dependencies if d["required"]]
        with tempfile.TemporaryDirectory() as temp:
            machine = Machine(Path(temp).resolve(), clone, required, hidden)
            result = machine.install(package)
            if result.returncode != 0:
                raise Failed(f"./install {package} with only its required dependencies: exit {result.returncode}\n"
                             f"{result.stdout}{result.stderr}".rstrip())
            REQUIRED_ONLY_CHECKS[package](machine)

    for dependency in dependencies:
        # A command its app keeps in a folder of its own, such as
        # /Applications/Ghostty.app, is on every machine here: the check
        # cannot take it away. .tests/test_install.py covers that lookup.
        found = INSTALL.outside_path(dependency)
        if found:
            unchecked.append(f"not checked without {dependency['command']}, in {os.path.dirname(found)}")
            continue
        missing = INSTALL.dependency_name(dependency)
        with tempfile.TemporaryDirectory() as temp:
            others = [d for d in dependencies if d is not dependency]
            machine = Machine(Path(temp).resolve(), clone, others, hidden)
            result = machine.install(package)
            output = result.stdout + result.stderr
            line = next((l for l in output.splitlines() if missing in l and dependency["hint"][PLATFORM] in l), None)
            if result.returncode != 0 or line is None:
                raise Failed(f"./install {package} without {missing}: exit {result.returncode}; "
                             f"expected {missing} named with its hint\n{output}".rstrip())
            if not machine.links():
                raise Failed(f"./install {package} without {missing} stowed nothing")
    return unchecked


def check_at_once(packages, command=(sys.executable, "-B", __file__)):
    """Check each package in a process of its own (`command` and its name),
    AT_ONCE at a time, and print what each says as it ends. Return how many
    failed."""
    def check_alone(package):
        return subprocess.run([*command, package], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace")

    failures = 0
    with ThreadPoolExecutor(AT_ONCE) as pool:
        # False sorts before True: the longest first, the others as named.
        checks = [pool.submit(check_alone, package) for package in sorted(packages, key=lambda p: p != LONGEST)]
        for ended in as_completed(checks):
            result = ended.result()
            print(result.stdout, end="", flush=True)
            failures += result.returncode != 0
    return failures


def main(args):
    known = manifests()
    if args == ["--list"]:
        print("\n".join(name for name in CHECKS if PLATFORM in known[name]["platforms"]))
        return 0
    packages = args or [name for name in CHECKS if PLATFORM in known[name]["platforms"]]
    unknown = [name for name in packages if name not in CHECKS]
    if unknown:
        print(f"no standalone check for: {', '.join(unknown)}", file=sys.stderr)
        return 2
    if len(packages) > 1:
        return 1 if check_at_once(packages) else 0
    # Every declared dependency is hidden from the system tools, so each
    # package sees only its own.
    hidden = {d["command"] for m in known.values() for d in m["dependencies"] if "command" in d}
    [package] = packages
    with tempfile.TemporaryDirectory() as temp:
        clone = Path(temp).resolve() / "dotfiles"
        copy_tree(clone)
        try:
            unchecked = check(package, known[package], clone, hidden)
        except Failed as failure:
            print(f"FAIL  {package}: {failure}")
            return 1
    print(f"ok    {package}" + "".join(f"\n      {u}" for u in unchecked))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
