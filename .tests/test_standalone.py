"""The standalone check's own parts.

Its machine: git there never reaches the user's credentials. Its checks clone
public repositories (TPM's plugins, Neovim's), and a credential helper set
outside HOME, such as the macOS keychain in Homebrew's or Xcode's gitconfig,
would otherwise run for them.

Its run(): a command that runs out of time fails and names what is still
running, so a hang says what it is waiting for.

Its run_in_terminal(): a tool that ends before its awaited screen fails.

Its packages, checked several at once: each failure is counted, and what each
said is shown.

Its run without a dependency: a font's links do not pass for the package's.

Its fish check: fish's first start leaves nothing running in the machine,
which the check removes once it is done.

What installs its dependencies on CI's macOS machine: an archive of the
installs gives the next machine the same files, and never those of another
version. What installs them on Ubuntu fails when a download does.

What runs it on Ubuntu in Docker: the container gets the folder that holds
git's data, which a worktree has outside its own.

The repository's root: loading the check and the tests leaves nothing there."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("standalone", REPO / ".tests/standalone.py")
standalone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(standalone)


@unittest.skipUnless(shutil.which("git") and shutil.which("stow"), "needs git and stow")
class MachineGitTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.machine = standalone.Machine(root, root / "dotfiles", [{"command": "git"}], {"git"})
        # A helper of the machine's own, as any config file could name one.
        self.called = root / "helper-called"
        (self.machine.home / ".gitconfig").write_text(
            f"[credential]\n\thelper = \"!f() {{ echo \\\"$1\\\" >> '{self.called}'; }}; f\"\n")

    def git(self, *args, **options):
        # A session of its own: no controlling terminal for git to prompt on.
        return subprocess.run(["git", *args], env=self.machine.env, cwd=self.machine.home, capture_output=True,
                              text=True, start_new_session=True, **options)

    def helpers(self):
        """The credential helpers git would run, read without running any: an
        empty value clears those before it (git-config(1), credential.helper)."""
        helpers = []
        for value in self.git("config", "--get-all", "credential.helper").stdout.splitlines():
            if value:
                helpers.append(value)
            else:
                helpers.clear()
        return helpers

    def test_git_has_no_credential_helper(self):
        self.assertEqual(self.helpers(), [])

    def test_a_credential_request_runs_no_helper_and_asks_nothing(self):
        # Checked first, so that a helper never runs here, even when one is set.
        self.assertEqual(self.helpers(), [])
        result = self.git("credential", "fill", input="protocol=https\nhost=example.invalid\n\n", timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("terminal prompts disabled", result.stderr)
        self.assertFalse(self.called.exists(), "git ran a credential helper")


@unittest.skipUnless(shutil.which("ps") and shutil.which("pkill"), "needs ps and pkill")
class RunTest(unittest.TestCase):
    def test_a_command_that_runs_out_of_time_names_what_is_still_running(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve() / "home"
        home.mkdir()
        # A server the command starts and leaves, as tmux's is: no child of
        # the command, and waiting on a child of its own.
        server = home / "server.sh"
        server.write_text("trap 'kill $child' TERM\nsleep 301 &\nchild=$!\nwait\n")
        self.addCleanup(subprocess.run, ["pkill", "-f", str(server)], capture_output=True)
        env = {"HOME": str(home), "PATH": os.environ["PATH"]}

        with self.assertRaises(standalone.Failed) as failed:
            standalone.run(["sh", "-c", f'(sh "{server}" >/dev/null 2>&1 &); exec sleep 302'], env, home,
                           "a stuck command", timeout=2)

        message = str(failed.exception)
        self.assertIn("a stuck command: still running after 2s", message)
        self.assertIn("sleep 302", message)  # the command itself
        self.assertIn("sleep 301", message)  # what the server it started waits on

    def test_a_command_that_must_say_one_line_fails_when_it_runs_out_of_time(self):
        with self.assertRaises(standalone.Failed) as failed:
            standalone.fail_unless_only_says(["sleep", "20"], {"HOME": "/no-home", "PATH": os.environ["PATH"]}, "/",
                                             "no projects", "a stuck command", timeout=1)

        message = str(failed.exception)
        self.assertIn("a stuck command: still running after 1s", message)
        self.assertIn("running: sleep 20", message)

    def test_a_fish_shortcut_has_the_time_limit_of_any_command(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name).resolve()
        fish = folder / "fish"
        fish.write_text("#!/bin/sh\nexec sleep 20\n")
        fish.chmod(0o755)
        env = {"HOME": str(folder), "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}

        # The limit a check gets that names none, without its two minutes.
        with mock.patch.object(standalone.fail_unless_only_says, "__defaults__", (False, 1)), \
                self.assertRaises(standalone.Failed) as failed:
            standalone.fail_unless_fish_only_says(SimpleNamespace(home=folder), env, "ke", "no multiplexer installed",
                                                  "fish's ke")

        self.assertIn("fish's ke: still running after 1s", str(failed.exception))


class RunInTerminalTest(unittest.TestCase):
    READY = (re.compile(b"ready"), "ready line")

    def run_in_terminal(self, script):
        """Run a shell script as a full-screen tool that Enter ends."""
        return standalone.run_in_terminal(["sh", "-c", script], {"PATH": os.environ["PATH"]}, "/", "a tool",
                                          keys=b"\r", wait_for=self.READY)

    def test_a_tool_that_draws_the_awaited_screen_and_ends_on_its_keys_passes(self):
        self.assertIn("ready", self.run_in_terminal("echo ready; read -r key"))

    def test_a_tool_that_ends_well_before_the_awaited_screen_fails(self):
        with self.assertRaises(standalone.Failed) as failed:
            self.run_in_terminal("sleep 0.2")

        self.assertIn("a tool: exit 0 before", str(failed.exception))
        self.assertIn("ready line", str(failed.exception))


class CheckAtOnceTest(unittest.TestCase):
    """check_at_once, with a shell script in place of each package's check:
    $1 is the package, and the script runs in a folder of the test's own."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()

    def check(self, packages, script):
        """What check_at_once returns, and what it prints."""
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            failures = standalone.check_at_once(packages, ["sh", "-c", f'cd "{self.folder}"; {script}', "check"])
        return failures, printed.getvalue()

    def test_two_packages_run_at_the_same_time(self):
        # Each ends well only once it has seen the other start.
        failures, printed = self.check(["eza", "tmux"], """
            touch "$1"; tries=0
            until [ -e eza ] && [ -e tmux ]; do
                tries=$((tries + 1)); [ $tries -lt 100 ] || { echo "$1 ran alone"; exit 1; }
                sleep 0.1
            done""")

        self.assertEqual((failures, printed), (0, ""))

    def test_no_more_than_at_once_run_together(self):
        packages = ["direnv", "eza", "fish", "tmux", "nvim"]
        # The shell counts the folders by their names alone: `ls` would look at
        # each, and fail at one whose check ended meanwhile.
        failures, printed = self.check(packages, """
            mkdir "running-$1"; (set -- running-*; echo $#); sleep 0.3; rmdir "running-$1"
            """)

        self.assertEqual(failures, 0, printed)
        together = [int(line) for line in printed.split()]
        self.assertEqual(len(together), len(packages))
        self.assertLessEqual(max(together), standalone.AT_ONCE)

    def test_the_longest_is_handed_out_first(self):
        # One at a time: of two that start together, either can be the first to say so.
        with mock.patch.object(standalone, "AT_ONCE", 1):
            failures, printed = self.check(["direnv", standalone.LONGEST, "eza"], 'echo "$1" >> started')

        self.assertEqual((failures, printed), (0, ""))
        started = (self.folder / "started").read_text().split()
        self.assertEqual(started, [standalone.LONGEST, "direnv", "eza"])

    def test_every_failure_counts_and_shows_what_it_said(self):
        failures, printed = self.check(["direnv", "eza", "fish"], """
            case $1 in
            direnv) echo "FAIL  direnv: why"; exit 1 ;;
            eza) echo "a traceback" >&2; kill -9 $$ ;;
            *) echo "ok    $1" ;;
            esac""")

        self.assertEqual(failures, 2)
        self.assertEqual(sorted(printed.splitlines()), ["FAIL  direnv: why", "a traceback", "ok    fish"])


@unittest.skipUnless(shutil.which("stow"), "needs stow")
class CheckWithoutADependencyTest(unittest.TestCase):
    def test_an_install_that_links_only_fonts_has_stowed_nothing(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        home, clone = root / "home", root / "dotfiles"
        folder = standalone.INSTALL.FONT_FOLDERS[standalone.PLATFORM][0]
        (home / folder).mkdir(parents=True)
        clone.mkdir()
        for font in ("AlphaMono", "AlphaSans"):
            (home / folder / f"{font}-Regular.ttf").write_text("")
        # It names each font that is not installed, and links nothing.
        (clone / "install").write_text(f"""
from pathlib import Path
for font in ("Alpha Mono", "Alpha Sans"):
    if not list((Path.home() / "{folder}").glob(font.replace(" ", "") + "*")):
        print(font, "install it")
""")
        fonts = [{"font": font, "required": False, "hint": {standalone.PLATFORM: "install it"}}
                 for font in ("Alpha Mono", "Alpha Sans")]

        with mock.patch.dict(os.environ, HOME=str(home)), mock.patch.object(standalone.INSTALL, "HOME", home), \
                mock.patch.dict(standalone.CHECKS, alpha=lambda machine: None), \
                self.assertRaisesRegex(standalone.Failed, "without Alpha Mono stowed nothing"):
            standalone.check("alpha", {"dependencies": fonts}, clone, set())


def running_in(folder):
    """The processes with `folder`, or a path in it, among their arguments,
    also as an option's value (--directory=<path>): pid to arguments. A path
    that only begins or ends with the folder's name is not one."""
    listed = subprocess.run(["ps", "-axww", "-o", "pid=,args="], capture_output=True, text=True, check=True).stdout

    def names_it(word):
        return word == str(folder) or word.startswith(f"{folder}{os.sep}")
    return {int(pid): args for pid, _, args in (line.strip().partition(" ") for line in listed.splitlines())
            if any(names_it(word) for word in re.split(r"[\s=]", args))}


def remove_once_nothing_runs(folder, wait=5):
    """End every process running in `folder`, with TERM, then KILL, waiting
    up to `wait` seconds after each, and remove the folder once none is
    left. While one is, the folder stays, and this fails naming it: a folder
    is removed only once nothing writes into it."""
    for sent in (signal.SIGTERM, signal.SIGKILL):
        for pid in running_in(folder):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, sent)
        deadline = time.monotonic() + wait
        while running_in(folder) and time.monotonic() < deadline:
            time.sleep(0.1)
        if not running_in(folder):
            shutil.rmtree(folder)
            return
    raise AssertionError(f"still running in {folder}, which stays:\n" + "\n".join(running_in(folder).values()))


@unittest.skipUnless(shutil.which("ps"), "needs ps")
class RemoveOnceNothingRunsTest(unittest.TestCase):
    def start(self, *args):
        """A shell that waits until it is ended, with `args` as its own."""
        process = subprocess.Popen(["sh", "-c", "while :; do sleep 1; done", "waits", *args], start_new_session=True)
        self.addCleanup(self.end_session, process)
        return process

    @staticmethod
    def end_session(process):
        """End the process and its sleep, which names no folder: the whole
        session it leads."""
        # PermissionError: macOS's, for a session only zombies are left in.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def test_ends_what_runs_in_the_folder_and_nothing_else(self):
        inside = [self.start(f"{self.folder}/wait.sh"), self.start(str(self.folder)),
                  self.start(f"--directory={self.folder}/cache")]
        outside = [self.start(f"{self.folder}-beside/wait.sh"), self.start(f"/elsewhere{self.folder}/wait.sh")]

        remove_once_nothing_runs(self.folder)

        self.assertFalse(self.folder.exists())
        for process in inside:
            self.assertIsNotNone(process.wait(timeout=5), process.args)
        for process in outside:
            self.assertIsNone(process.poll(), f"ended a process outside the folder: {process.args}")

    def test_keeps_a_folder_something_still_runs_in(self):
        self.start(f"{self.folder}/wait.sh")

        # As a process that no signal ends in time.
        with mock.patch.object(os, "kill"), self.assertRaises(AssertionError) as failed:
            remove_once_nothing_runs(self.folder, wait=0.2)

        self.assertIn(f"{self.folder}/wait.sh", str(failed.exception))
        self.assertTrue(self.folder.exists())


@unittest.skipUnless(shutil.which("fish") and shutil.which("stow") and shutil.which("ps"), "needs fish, stow and ps")
class FishFirstStartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.clone = Path(temp.name).resolve() / "dotfiles"
        standalone.copy_tree(cls.clone)

    def test_starts_nothing_that_outlives_it(self):
        root = Path(tempfile.mkdtemp()).resolve()
        # Anything the check left running there ends before the folder goes.
        self.addCleanup(remove_once_nothing_runs, root)
        manifest = standalone.manifests()["fish"]
        required = [d for d in manifest["dependencies"] if d["required"]]
        machine = standalone.Machine(root, self.clone, required, {d["command"] for d in required})
        self.assertEqual(machine.install("fish").returncode, 0)

        standalone.check_fish_first_start(machine, "fish's first start", machine.env)

        # fish reads the man pages into completions on its first start, in a
        # process it leaves running: one that outlives the check writes into
        # the machine while it is removed. It is done, or never started.
        self.assertEqual(running_in(root), {}, "still running in the machine as the check ends")
        generated = machine.home / ".cache/fish/generated_completions"
        made = len(list(generated.iterdir())) if generated.exists() else 0
        self.assertEqual(made, 0, "fish read the man pages into completions on its first start")


# Linux has another tar: its -U removes no folder, and stops there.
@unittest.skipUnless(sys.platform == "darwin", "macOS alone runs it")
class MacosDepsTest(unittest.TestCase):
    """.tests/macos-deps.sh on machines of the test's own: a folder stands for
    /, and a `brew` that writes there what an install would, and a `sudo`
    that only runs its command, stand before the system's tools."""

    BREW = """#!/bin/sh
        echo "$*" >>"$CALLS"
        case "$*" in
        *"$BREW_FAILS"*) exit 1 ;;
        deps*) echo ncurses ;;
        info*--formula*ncurses*) cat "$INFO/formulae" ;;
        info*--cask*) cat "$INFO/casks" ;;
        "install --cask "*)
            cd "$MACOS_DEPS_ROOT"
            mkdir -p Applications/Ghostty.app "Applications/An App.app" "$HOME/Library/Fonts"
            mkdir -p "Library/Application Support/org.pqrs"
            echo ghostty >Applications/Ghostty.app/ghostty
            echo cli >"Applications/An App.app/cli"
            ln -s "../../../Applications/An App.app/cli" opt/homebrew/bin/cli
            echo font >"$HOME/Library/Fonts/Hack.ttf" ;;
        "install "*)
            cd "$MACOS_DEPS_ROOT/opt/homebrew"
            mkdir -p Cellar/tmux/3/bin bin opt
            echo tmux >Cellar/tmux/3/bin/tmux; chmod 755 Cellar/tmux/3/bin/tmux
            touch -t 202001010000 Cellar/tmux/3/bin/tmux
            ln -sf ../Cellar/tmux/3/bin/tmux bin/tmux; ln -sf ../Cellar/tmux/3 opt/tmux
            # A folder one package alone was in is a link to it, until a second comes.
            rm share; mkdir share; ln -s ../Cellar/xorg/share/x.pc share/x.pc; echo tmux >share/tmux.pc
            echo index >Library/index ;;
        esac
        """

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.stubs, self.calls = self.folder / "stubs", self.folder / "calls"
        self.stubs.mkdir()
        for name, text in {"brew": self.BREW, "sudo": '#!/bin/sh\nexec "$@"\n'}.items():
            (self.stubs / name).write_text(text)
            (self.stubs / name).chmod(0o755)
        self.formula = {"name": "tmux", "bottle": {"stable": {"files": {"arm64": {"sha256": "aa"}}}}}
        self.needed = {"name": "ncurses", "bottle": {"stable": {"files": {"arm64": {"sha256": "ee"}}}}}
        self.cask = {"token": "ghostty", "version": "1", "sha256": "bb"}

    def machine(self, name):
        """A machine's /, with what it has before any install."""
        root = self.folder / name
        for folder in ("opt/homebrew/Library", "opt/homebrew/bin", "opt/homebrew/Cellar/xorg/share",
                       "Applications/Xcode.app", "home"):
            (root / folder).mkdir(parents=True)
        (root / "opt/homebrew/Cellar/xorg/share/x.pc").write_text("xorg")
        (root / "opt/homebrew/share").symlink_to("Cellar/xorg/share")
        (root / "opt/homebrew/bin/brew").write_text("the machine's own")
        return root

    def run_script(self, argument, root=None, brew_fails="nothing", **changed):
        (self.folder / "formulae").write_text(json.dumps({"formulae": [self.formula, self.needed]}))
        (self.folder / "casks").write_text(json.dumps({"casks": [self.cask]}))
        root = root or self.folder
        env = {"PATH": f"{self.stubs}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": f"{root}/home", "MACOS_DEPS_ROOT": f"{root}/",
               "CALLS": str(self.calls), "INFO": str(self.folder), "BREW_FAILS": brew_fails,
               "GITHUB_ACTIONS": "true", "ImageOS": "macos26", "ImageVersion": "1", **changed}
        return subprocess.run(["sh", str(REPO / ".tests/macos-deps.sh"), str(argument)], env=env, capture_output=True,
                              text=True)

    def key(self, **changed):
        result = self.run_script("--key", **changed)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"\Ahomebrew-[\w.-]+-[0-9a-f]{32}\n\Z")
        return result.stdout

    @staticmethod
    def files(root):
        """Each path under `root`: a link's target, or a file's mode and text."""
        return {str(path.relative_to(root)): os.readlink(path) if path.is_symlink() else
                (path.stat().st_mode, path.read_text() if path.is_file() else None) for path in root.rglob("*")}

    def test_the_next_machine_gets_from_the_archive_what_the_first_installed(self):
        first, second, archive = self.machine("first"), self.machine("second"), self.folder / "homebrew.tar"
        result = self.run_script(archive, first)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("install", self.calls.read_text())
        self.calls.unlink()

        result = self.run_script(archive, second)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.calls.exists(), "Homebrew ran although there is an archive")
        installed = self.files(first)
        # Homebrew's own index is the one thing an archive leaves out.
        del installed["opt/homebrew/Library/index"]
        # Each machine's home is in its own /, so its fonts are as well.
        self.assertIn("home/Library/Fonts/Hack.ttf", installed)
        self.assertEqual(self.files(second), installed)

    def test_an_install_that_fails_leaves_no_archive(self):
        for fails in ("install stow", "install --cask"):
            with self.subTest(fails=fails):
                archive = self.folder / "homebrew.tar"
                result = self.run_script(archive, self.machine(fails), brew_fails=fails)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(archive.exists())

    def test_the_name_is_the_same_until_something_in_it_changes(self):
        names = [self.key()]
        self.assertEqual(self.key(), names[0])
        names.append(self.key(ImageVersion="2"))
        self.formula["bottle"]["stable"]["files"]["arm64"]["sha256"] = "cc"
        names.append(self.key())
        self.needed["bottle"]["stable"]["files"]["arm64"]["sha256"] = "ff"
        names.append(self.key())
        self.cask["sha256"] = "dd"
        names.append(self.key())
        self.assertEqual(len(set(names)), len(names), names)

    def test_what_has_no_checksum_is_never_named_twice_alike(self):
        self.cask["sha256"] = "no_check"
        self.assertNotEqual(self.key(), self.key())
        self.cask["sha256"] = "bb"
        for bottle in ({}, None, {"stable": None}, {"stable": {"files": {}}}):
            with self.subTest(bottle=bottle):
                self.formula["bottle"] = bottle
                self.assertNotEqual(self.key(), self.key())

    def test_no_name_when_homebrew_cannot_say_what_it_would_install(self):
        for fails in ("deps", "--formula", "--cask"):
            with self.subTest(fails=fails):
                result = self.run_script("--key", brew_fails=fails)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_runs_on_a_ci_machine_only(self):
        result = self.run_script(self.folder / "homebrew.tar", GITHUB_ACTIONS="")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.calls.exists())


class UbuntuDepsTest(unittest.TestCase):
    """.tests/ubuntu-deps.sh with a stand-in for each command it runs, and no
    other on PATH: `sudo` runs curl alone, which downloads nothing."""

    def run_script(self, failing_download):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name).resolve()
        stubs = folder / "stubs"
        stubs.mkdir()
        for name, text in {"id": "echo 1000", "uname": "echo x86_64", "mkdir": "", "tar": "",
                           "sudo": '[ "$1" != curl ] || exec "$@"',
                           "curl": f'case "$*" in *"{failing_download}"*) exit 22 ;; esac'}.items():
            (stubs / name).write_text(f"#!/bin/sh\n{text}\n")
            (stubs / name).chmod(0o755)
        # Relative: a colon in the folder's own path would split it, and end at the system's sudo.
        env = {"PATH": "stubs", "HOME": str(folder)}
        return subprocess.run(["/bin/sh", str(REPO / ".tests/ubuntu-deps.sh")], cwd=folder, env=env,
                              capture_output=True, text=True)

    def test_a_failed_tree_sitter_download_fails_it(self):
        self.assertEqual(self.run_script("no such download").returncode, 0)
        self.assertNotEqual(self.run_script("tree-sitter-linux").returncode, 0)


@unittest.skipUnless(shutil.which("git"), "needs git")
class LinuxShTest(unittest.TestCase):
    """.tests/linux.sh with a `docker` that only notes what it was asked to
    run: the tests there read the repository with git."""

    def test_git_finds_its_data_in_the_container_from_a_worktree(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        main, worktree, asked = root / "main", root / "job", root / "asked"
        for name in (".tests/linux.sh", ".github/workflows/standalone.yml"):
            (main / name).parent.mkdir(parents=True)
            shutil.copy2(REPO / name, main / name)
        docker = root / "bin/docker"
        docker.parent.mkdir()
        docker.write_text(f'#!/bin/sh\n[ "$1" = info ] || printf "%s\\n" "$@" >"{asked}"\n')
        docker.chmod(0o755)
        # None of the variables git sets for a hook, which may run this test.
        env = {"PATH": f"{docker.parent}{os.pathsep}{os.environ['PATH']}", "HOME": str(root)}
        for args in (["init", "-q"], ["add", "."],
                     ["-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "first"],
                     ["worktree", "add", "-q", str(worktree)]):
            subprocess.run(["git", *args], cwd=main, env=env, check=True, capture_output=True)

        result = subprocess.run(["sh", str(worktree / ".tests/linux.sh")], env=env, capture_output=True, text=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        words = asked.read_text().splitlines()
        mounts = [value for option, value in zip(words, words[1:]) if option == "-v"]
        # The worktree's .git names the second folder by its path here.
        self.assertEqual(mounts, [f"{worktree}:/dotfiles:ro", f"{main}/.git:{main}/.git:ro"])


@unittest.skipUnless(shutil.which("git"), "needs git")
class RootTest(unittest.TestCase):
    """The check and the tests load ./install and theme-sync as modules, and
    Python keeps a module's bytecode in a __pycache__ folder beside it: at the
    repository's root, where `stow */` takes every folder that is not hidden
    for a package (README.md, Package layout)."""

    def test_loading_each_of_the_tests_files_adds_nothing_to_the_root(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        clone = Path(temp.name).resolve() / "dotfiles"
        standalone.copy_tree(clone)
        before = {path.name for path in clone.iterdir()}
        modules = sorted(path.stem for path in (clone / ".tests").glob("*.py"))
        self.assertIn("standalone", modules)
        # A Python that keeps bytecode, as `python3 .tests/standalone.py` is:
        # without -B, and without the variable that stands for it.
        env = {name: value for name, value in os.environ.items() if name != "PYTHONDONTWRITEBYTECODE"}
        # Each file in a Python of its own, as when it alone is run: one that
        # loads a root script must not count on what another has set. Then
        # each again, from the bytecode the first run kept in .tests/.
        for run in ("a first run", "a second run"):
            for module in modules:
                with self.subTest(run, module=module):
                    loaded = subprocess.run([sys.executable, "-c", f"import {module}"], cwd=clone / ".tests", env=env,
                                            capture_output=True, text=True)

                    self.assertEqual(loaded.returncode, 0, loaded.stderr)
                    added = sorted(path for path in clone.iterdir() if path.name not in before)
                    # Gone again before the next file is judged for what it adds itself.
                    for path in added:
                        shutil.rmtree(path)
                    self.assertEqual([path.name for path in added], [])


if __name__ == "__main__":
    unittest.main()
