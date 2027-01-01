#!/usr/bin/env python3
"""Faces: a little character beside every agent and workspace in Herdr's sidebar.

The character shows the agent's state by what it is doing: awake at a prompt
when ready, asleep when idle, busy (and animated) while working, waving when it
needs you, pleased when done. A space with no agent in it shows the character
with a blank screen. Only the character has the state's color (gray when
empty or asleep); every line of text has its workspace's color (identity.py),
and so does Bit, which is text. Only an agent asleep is all gray.

Ready is this plugin's own state. Herdr calls an agent idle as soon as it is
neither working nor waiting to be seen; here it stays ready until it has gone
fifteen minutes (`faces.py awake <minutes>`) without being given work since you
saw it finished, and only then falls asleep. An agent asleep is one gray line.
A day after you saw it finished it has settled: the inbox only counts it. One
whose worktree has work that has not landed, or that you hold, stays awake; one
you have dealt with settles at once (standing).
It works for every agent Herdr lists, whatever harness runs it, because it only
reads Herdr's own state.

    faces.py run            keep the faces up to date (Herdr starts this; see herdr-plugin.toml)
    faces.py pick           choose the character in a picker (bound to prefix i)
    faces.py set <choice>   choose it from the command line: byte, wisp, bit or mixed
    faces.py awake <min>    how long an agent stays ready after you see it finished (0: never)
    faces.py view <view>    the Agents panel: inbox (what has not settled, needs-you first), all, or toggle
    faces.py hold           keep the focused pane's agent in the inbox, or let it go (bound to prefix m)
    faces.py dealt          take it out of the inbox until its state changes (bound to prefix Shift-m)
    faces.py show           print the current choice and every character's faces
    faces.py rules          print the tokens and their color rules, as config.base.toml must have them

`run` is one long-lived process per Herdr server. It reads the session about
once a second (every 0.4s while an agent is working, to step the animation) and
sets these tokens, which the sidebar rows show:

    face     line 1  the character, then the task or the workspace's name; a
                     worktree space's name is its job, its branch (space_name)
    faded    line 1  instead of face, in gray, for an agent asleep: the
                     character, the task and how long it has rested (fade)
    detail   line 2  the agent's space (its project, when line 1 says the
                     space), its harness unless Pi, "review" or "held" when
                     that keeps it in the inbox, and how long it has been at
                     work, waiting for you or at rest; none for an agent
                     asleep; for a workspace, its branch,
                     ahead/behind counts and changed files, left out when that
                     is a plain main; for a worktree space, its progress or
                     "merged · remove?" (progress_text)
    note     line 3  the agent's activity, when it says more than the face
    alert    line 3  instead of note, in bold, when the activity needs you
    tree1-6  then    a Pi parent's subagents, one per line, as a tree:
                     `├── <face> reviewer`, from its child1-6 tokens, and
                     their own subagents one level deeper: `│   └── <face> scout`
    asleep   none    "yes" on the pane of an agent asleep, "settled" a day
                     after you saw it finished, "dealt" once you have dealt
                     with it, for the inbox's filter
    rest     none    "awake", or when an agent asleep came to rest, for the
                     inbox's order

Lines 2 and 3 are this plugin's work only so that they can start under the
name: Herdr indents them by a fixed two cells, so each begins with blank cells
that make up the difference.

It also gives each agent its task as its name in Herdr, which the sidebar does
not show and the Moshi app does (agent_names.py).

Herdr runs it at startup, and again when an agent appears or you switch space; a
second copy sees the first one's lock and exits, so a copy that died is
replaced then.

Working agent and workspace faces animate on the same frame clock. Other
rows stay still. Herdr logs workspace metadata updates, but its existing
server-log writer caps the file at 5 MiB; no extra rotation is needed.
"""
import fcntl
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, os.pardir, "scripts")]
from characters import CHARACTERS, CHOICES, DEFAULT_CHOICE, FACE_LABELS, FACES, STATES, character_for, face, indent  # noqa: E402
import identity  # noqa: E402
from agent_names import AgentNames  # noqa: E402
from identity import TitleColors  # noqa: E402
from kept import kept_as, load_times, save_times, write_json  # noqa: E402

PLUGIN_ID = "dotfiles.faces"
SOURCE = "dotfiles:faces"
TOKEN = "face"
FADED = "faded"
DETAIL, NOTE, ALERT = "detail", "note", "alert"
# The dotfiles Pi reporter's children of a parent ("<state> <name>", "sub
# <state> <name>" for a subagent's own subagent, or "more <n>"), and the tree
# lines drawn from them. pi-extension/children.mjs TREE_ROWS and
# config.base.toml's rows match this count.
CHILDREN = tuple("child%d" % n for n in range(1, 7))
TREE = tuple("tree%d" % n for n in range(1, 7))
BRANCH, LAST = "├── ", "└── "
SUB = "sub "                 # a row one level deeper, under the subagent above it (children.mjs SUB)
TRUNK, GAP = "│   ", "    "   # before a deeper row: its subagent has a row after it, or not
QUIET = ("Ready", "Working", "Finished")   # activities the face already shows
USUAL_HARNESS = "pi"         # line 2 names an agent's harness only when it is another
NEEDS_YOU = ("Waiting for you", "60s", "Failed", "not done")   # activities shown in bold
BUSY = ("working", "blocked")             # being given work, or in the middle of it
UNSEEN = "done"              # finished, not yet looked at: its time to sleep has not started
AWAKE_MINUTES = 15           # an idle agent stays ready this long after you saw its last work end
SETTLED_SECONDS = 24 * 3600  # an agent asleep leaves the inbox this long after you saw its last work end
GIT_SECONDS = 4              # between looks at each workspace's branch and each worktree's progress
FRAME_SECONDS = 0.4          # one animation step
IDLE_SECONDS = 1.0           # between looks when nothing is working
# How long a face outlives a dead updater, and how often it is sent again so
# that it never expires under a live one. Unchanged workspace tokens are
# renewed rarely; animation updates only the face, not git/detail tokens.
TTL_MS = {"pane": 300_000, "workspace": 86_400_000}
REFRESH_SECONDS = {"pane": 60, "workspace": 6 * 3600}
VALUE_LIMIT = 80             # Herdr cuts token values here
GIVE_UP_AFTER = 5            # failed reads in a row: the server has gone


# ---- what the sidebar should show ------------------------------------------
def fit(glyphs, name):
    return (glyphs + " " + name)[:VALUE_LIMIT].rstrip()


def status_of(entry, awake=frozenset()):
    """The state to show. `awake` holds the panes whose idle agents are still ready."""
    status = entry.get("agent_status")
    if status == "idle" and entry.get("pane_id") in awake:
        return "ready"
    return status if status in STATES else "unknown"


def agents_by_workspace(snapshot, awake=frozenset()):
    found = {}
    for agent in snapshot.get("agents") or []:
        found.setdefault(agent.get("workspace_id"), []).append((status_of(agent, awake), agent.get("agent") or ""))
    return found


def workspace_status(workspace, agents):
    """Herdr's roll-up of the workspace's agents; an idle one is ready while any agent in it is."""
    status = status_of(workspace)
    return "ready" if status == "idle" and any(s == "ready" for s, _ in agents or ()) else status


def workspace_character(workspace, agents, choice):
    """(the character a workspace wears, which of its FACES it shows).

    It wears the character of an agent in the workspace's state; with no
    agent, the one an agent of no known kind would get, with its empty face."""
    if not agents:
        return character_for(choice, ""), "empty"
    status = workspace_status(workspace, agents)
    return character_for(choice, next((k for s, k in agents if s == status), agents[0][1])), status


class Awake:
    """Which agents are still awake: at work, seen finished, or first seen, less than a while ago.

    Keeps the time each agent came to rest, in a file, so that a restarted
    updater does not wake everyone up. An agent at rest is one Herdr calls
    neither busy nor done: a done agent's end has not been seen, so its time
    starts when it is. An agent seen for the first time counts from then."""

    def __init__(self, path, now=time.time):
        self.path, self.now = path, now
        self.rested = {k: v for k, v in load_times(path).items() if isinstance(v, (int, float))}

    def update(self, snapshot, seconds, finished=frozenset()):
        """The panes whose agents came to rest less than `seconds` ago. `finished` (Ages.finished) did so since the last look."""
        now = self.now()
        resting = [a for a in snapshot.get("agents") or [] if a.get("agent_status") not in BUSY + (UNSEEN,)]
        # The pane id alone: a file from before kept_as.
        rested = {kept_as(a): now if kept_as(a) in finished else self.rested.get(kept_as(a), self.rested.get(a["pane_id"], now))
                  for a in resting}
        if rested != self.rested:               # only when an agent starts, stops, arrives or leaves
            self.rested = rested
            save_times(self.path, rested)
        return frozenset(a["pane_id"] for a in resting if now - rested[kept_as(a)] < seconds)


class Ages:
    """How long each agent has been at work, waiting for you, or at rest.

    Herdr gives no times, so the start of each is kept in a file, for a
    restarted updater. Seeing a finished agent changes nothing: its rest began
    when its work ended. A state Herdr does not know leaves the last one.

    Work can come and go between two looks. Herdr numbers each finish and each
    change of state, so a new number starts the time of a rest or a wait again."""
    PHASES = {"working": "work", "blocked": "wait", "idle": "rest", "done": "rest"}

    def __init__(self, path, now=time.time):
        self.path, self.now = path, now
        self.finished = frozenset()         # who finished something between the last two looks
        self.since = {who: entry for who, entry in load_times(path).items()
                      if isinstance(entry, list) and len(entry) in (2, 3) and isinstance(entry[1], (int, float))}

    @staticmethod
    def number(agent, phase):
        """Which rest or wait this is; None where Herdr does not say."""
        return agent.get({"rest": "completion_seq", "wait": "state_change_seq"}.get(phase))

    def update(self, snapshot, rested):
        """{pane id: seconds}. `rested` (Awake.rested) dates an agent already at rest when it is first seen here."""
        now, since, ages, finished = self.now(), {}, {}, set()
        for agent in snapshot.get("agents") or []:
            who = kept_as(agent)
            was = self.since.get(who)
            phase = self.PHASES.get(agent.get("agent_status")) or (was[0] if was else "rest")
            number = self.number(agent, phase)
            known = was[2] if was and len(was) == 3 else number         # two: the number is not known yet
            if was and phase == "wait" and agent.get("agent_status") not in self.PHASES:
                since[who] = was[:2]            # the change to this state has a number, and so will the one back
            elif was and was[0] == phase and number in (None, known):
                since[who] = [phase, was[1], known]
            else:
                if was and was[0] == phase == "rest":
                    finished.add(who)
                since[who] = [phase, now if was or phase != "rest" else rested.get(who, rested.get(agent["pane_id"], now)), number]
            ages[agent["pane_id"]] = now - since[who][1]
        self.finished = frozenset(finished)
        if since != self.since:
            self.since = since
            save_times(self.path, since)
        return ages


def age_text(seconds):
    """"<1m", "12m", "3h", "11d"."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "<1m"
    if minutes < 60:
        return "%dm" % minutes
    return "%dh" % (minutes // 60) if minutes < 24 * 60 else "%dd" % (minutes // (24 * 60))


# The pane tokens the inbox reads (INBOX). ASLEEP is "yes" while its agent is
# asleep, "settled" a day after it came to rest, and "dealt" once you have dealt
# with it. REST puts the agents in order, highest first: "awake", then the second at
# which each one asleep came to rest (letters sort above digits).
ASLEEP, REST = "asleep", "rest"


MARKS = ("hold", "dealt")


def load_marks(path):
    """{agent (kept_as): [one of MARKS, its state_change_seq then, its session where Herdr knew it]}: what you marked with `mark`."""
    return {who: entry for who, entry in load_times(path).items()
            if isinstance(entry, list) and len(entry) in (2, 3) and entry[0] in MARKS and isinstance(entry[1], int)}


def session_of(agent):
    return (agent.get("agent_session") or {}).get("value")


def mark_on(agent, marks):
    """An agent's entry in `marks`, or None.

    A restarted server resumes an agent in its pane, in a new terminal: a hold
    from before is still its own when the session is the same. "dealt" is not
    looked for, as the new server numbers the changes of state from the start."""
    who, session = kept_as(agent), session_of(agent)
    if who in marks or not session:
        return marks.get(who)
    return next((entry for key, entry in marks.items()
                 if key.split(" ")[0] == agent["pane_id"] and entry[0] == "hold" and entry[2:] == [session]), None)


def standing(snapshot, awake, marks, git):
    """(the panes whose agents are awake, {pane: why one at rest is kept so}, the panes you have dealt with).

    An agent at rest stays awake while you hold it ("held") or its worktree
    space has work that has not landed on main ("review"). One you have dealt
    with does not, nor does it need you, until its state changes: Herdr
    numbers each change (state_change_seq)."""
    workspaces = {w["workspace_id"]: w for w in snapshot.get("workspaces") or []}
    why, dealt = {}, set()
    for agent in snapshot.get("agents") or []:
        pane, status = agent["pane_id"], agent.get("agent_status")
        mark, seq = (mark_on(agent, marks) or (None, None))[:2]
        if mark == "dealt" and seq == agent.get("state_change_seq") and status != "working":
            dealt.add(pane)
        elif status not in ("idle", UNSEEN):
            continue
        elif mark == "hold":
            why[pane] = "held"
        elif unlanded(workspaces.get(agent.get("workspace_id"), {}), git):
            why[pane] = "review"
    return (awake | set(why)) - dealt, why, frozenset(dealt)


def unlanded(workspace, git):
    """Has a worktree space commits main does not have, or files not committed?"""
    checkout = linked_checkout(workspace)
    if not checkout:
        return False                            # in a main checkout nothing says whose the work is
    ahead, _ = git.progress(checkout) or (0, False)
    dirty = git.dirty(checkout)
    if dirty is None:                           # not read yet: git-changes' last count
        dirty = (workspace.get("tokens") or {}).get("changes")
    return bool(ahead or dirty)


def rest_marks(snapshot, awake, rested, now, dealt=frozenset()):
    """{("pane", id): {ASLEEP: ..., REST: ...}}: the marks of each agent, and
    those to clear on a pane that has no agent any more.

    The values are plain: the space's color marker (identity.apply) would keep
    the inbox's filter from matching them."""
    out = {}
    for agent in snapshot.get("agents") or []:
        asleep, rest = None, "awake"
        if status_of(agent, awake) == "idle":
            since = rested[kept_as(agent)]
            asleep, rest = "settled" if now - since >= SETTLED_SECONDS else "yes", "%010d" % since
        if agent["pane_id"] in dealt:
            asleep = "dealt"
        out[("pane", agent["pane_id"])] = wanted_or_set(agent.get("tokens") or {}, {ASLEEP: asleep, REST: rest})
    for pane in snapshot.get("panes") or []:
        out.setdefault(("pane", pane["pane_id"]), wanted_or_set(pane.get("tokens") or {}, {ASLEEP: None, REST: None}))
    return {key: marks for key, marks in out.items() if marks}


def wanted_or_set(have, want):
    """The tokens of `want` to report: those with a text, and those to clear because they are set."""
    return {token: text for token, text in want.items() if text is not None or token in have}


WORKTREE_BRANCH_PREFIX = "worktree/"   # before the branch name of a worktree Herdr names itself


def linked_checkout(workspace):
    """A worktree space's checkout folder, or None for any other space."""
    worktree = workspace.get("worktree") or {}
    return worktree.get("checkout_path") if worktree.get("is_linked_worktree") else None


def first_folder(workspace, snapshot):
    """The folder of a workspace's first pane that has one."""
    for pane in snapshot.get("panes") or []:
        if pane.get("workspace_id") == workspace["workspace_id"] and (pane.get("cwd") or pane.get("foreground_cwd")):
            return pane.get("cwd") or pane.get("foreground_cwd")
    return None


def oldest_folder(workspace, snapshot):
    """The folder of the pane made first, wherever it lies now: ids count up (`w1:p9`, `w1:pA`, `w1:pZ`, `w1:p0`, `w1:p11`)."""
    panes = [p for p in snapshot.get("panes") or [] if p.get("workspace_id") == workspace["workspace_id"]]
    return min(panes, key=lambda p: (len(p["pane_id"]), p["pane_id"].replace("0", "~"))).get("cwd") if panes else None


def space_name(workspace, snapshot, git_line):
    """A space's own name. A worktree space is named after its job,
    its branch, after the area the project picker made it for unless the name
    already starts with it (`herdr/silver-cloud`, `herdr-sidebar`)."""
    label = workspace.get("label") or ""
    checkout = linked_checkout(workspace)
    # Herdr labels a worktree space after its checkout's folder, or its first pane's
    # once that is another one; any other label is the owner's own.
    if not checkout or label not in [os.path.basename(folder.rstrip("/")) for folder in (checkout, oldest_folder(workspace, snapshot) or checkout)]:
        return label
    job = branch_of(git_line(checkout)).removeprefix(WORKTREE_BRANCH_PREFIX) or label
    area = (workspace.get("tokens") or {}).get("area")
    if not area or job == area or job.startswith((area + "-", area + "/")):
        return job
    return f"{area}/{job}"


def space_names(snapshot, git_line):
    """{workspace id: the name on its line 1}: its own name, numbered from the
    second space with that name on (`repos`, `repos 2`)."""
    workspaces = snapshot.get("workspaces") or []
    own = {w["workspace_id"]: space_name(w, snapshot, git_line) for w in workspaces}
    names = {}
    for workspace, name in own.items():
        shown, number = name, 1
        while shown in names.values() or number > 1 and shown in own.values():
            number += 1
            shown = "%s %d" % (name, number)
        names[workspace] = shown
    return names


def tab_labels(snapshot):
    return {t["tab_id"]: t.get("label") or "" for t in snapshot.get("tabs") or []}


def agent_name(agent, tabs):
    """The name on an agent's line 1: its task, else its tab's name, else its kind."""
    return (agent.get("tokens") or {}).get("topic") or tabs.get(agent.get("tab_id")) or agent.get("agent") or "agent"


def wanted(snapshot, choice, frame, awake=frozenset(), git_line=lambda folder: None):
    """({("pane"|"workspace", id): text or None}, is any agent working).

    None clears the token: the pane has a face but no agent any more.
    `git_line` gives a folder's branch line (git_line below), for the name of
    a worktree space."""
    tabs = tab_labels(snapshot)
    want, working = {}, False
    for agent in snapshot.get("agents") or []:
        status = status_of(agent, awake)
        kind = agent.get("agent") or ""
        want[("pane", agent["pane_id"])] = fit(face(character_for(choice, kind), status, frame), agent_name(agent, tabs))
        working = working or status == "working"
    for pane in snapshot.get("panes") or []:
        if TOKEN in (pane.get("tokens") or {}) and ("pane", pane["pane_id"]) not in want:
            want[("pane", pane["pane_id"])] = None
    by_workspace, names = agents_by_workspace(snapshot, awake), space_names(snapshot, git_line)
    for workspace in snapshot.get("workspaces") or []:
        agents = by_workspace.get(workspace["workspace_id"])
        character, which = workspace_character(workspace, agents, choice)
        # Use the agent frame clock so the working face moves in both panels.
        want[("workspace", workspace["workspace_id"])] = fit(face(character, which, frame), names[workspace["workspace_id"]])
        working = working or which == "working"
    return want, working


def folder_of(workspace, snapshot):
    """Where a workspace's repository is looked for: a worktree space's checkout, else its project, else its first pane's folder."""
    folder = linked_checkout(workspace) or (workspace.get("tokens") or {}).get("project_path")
    return folder or first_folder(workspace, snapshot)


def progress_text(progress, changes):
    """What a worktree space's line 2 says before its changed files: "↑3", or
    "merged · remove?" once its work has landed and no file is changed. None
    with no commit ahead of main."""
    ahead, landed = progress
    if landed and not changes:
        return "merged · remove?"
    return "↑%d" % ahead if ahead else None


def space_and_folder(agent, workspace, label):
    """An agent's space, its name `label` as on the space's own line 1, and the first
    folder below the space's project folder that the agent works in
    (`dotfiles/herdr`): the space alone at the project folder, outside it, or
    in a space with no project folder."""
    project = (workspace.get("tokens") or {}).get("project_path")
    folder = agent.get("foreground_cwd") or agent.get("cwd")
    if not (label and project and folder):
        return label
    project, folder = os.path.normpath(project), os.path.normpath(folder)
    if not folder.startswith(project + os.sep):
        return label
    return f"{label}/{folder[len(project) + 1:].split(os.sep)[0]}"


def described(snapshot, choice, git_line, awake=frozenset(), progress_of=lambda checkout: None, ages=None, why=None):
    """{("pane"|"workspace", id): {"detail": text or None, "note": text or None, "alert": text or None}}: lines 2 and 3.

    Line 2 of an agent is its space (space_and_folder), or when line 1 says that
    already its worktree space's project; then its harness, `why` it is kept
    awake (standing), and its age from `ages` (Ages.update). Line 2 of a space is its branch (`git_line`
    gives a folder's), then its changed files. A worktree space has its progress in place of the branch
    (`progress_of` gives a checkout's worktree_progress), once that is read.
    Line 3 is the activity: `alert` when it needs you, otherwise `note`.
    Each starts with the blank cells that put it under the name. None clears a
    token that is set and no longer wanted; a token that is neither is left out."""
    def under(character, text):
        return (indent(character) + text)[:VALUE_LIMIT].rstrip() if text else None

    workspaces = {w["workspace_id"]: w for w in snapshot.get("workspaces") or []}
    tabs, names = tab_labels(snapshot), space_names(snapshot, git_line)
    out = {}
    for agent in snapshot.get("agents") or []:
        tokens, kind = agent.get("tokens") or {}, agent.get("agent") or ""
        character = character_for(choice, kind)
        workspace = workspaces.get(agent.get("workspace_id"), {})
        where = space_and_folder(agent, workspace, names.get(agent.get("workspace_id"), ""))
        if where == agent_name(agent, tabs):                    # line 1 says it already
            where = workspace["worktree"].get("repo_name") if linked_checkout(workspace) else ""
        age = age_text(ages[agent["pane_id"]]) if ages else ""
        where = " · ".join(part for part in (where, "" if kind == USUAL_HARNESS else kind, (why or {}).get(agent["pane_id"]), age) if part)
        activity = tokens.get("activity") or ""
        activity = under(character, "" if activity in QUIET else activity)
        urgent = bool(activity) and any(words in activity for words in NEEDS_YOU)
        out[("pane", agent["pane_id"])] = wanted_or_set(tokens, {
            DETAIL: under(character, where), NOTE: None if urgent else activity, ALERT: activity if urgent else None})
    for pane in snapshot.get("panes") or []:
        if ("pane", pane["pane_id"]) not in out:                 # no agent here any more
            out[("pane", pane["pane_id"])] = wanted_or_set(pane.get("tokens") or {}, {DETAIL: None, NOTE: None, ALERT: None})
    by_workspace = agents_by_workspace(snapshot, awake)
    for workspace in snapshot.get("workspaces") or []:
        tokens = workspace.get("tokens") or {}
        character, _ = workspace_character(workspace, by_workspace.get(workspace["workspace_id"]), choice)
        changes, checkout = tokens.get("changes"), linked_checkout(workspace)
        progress = progress_of(checkout) if checkout else None
        if progress is not None:
            first = progress_text(progress, changes)
        else:
            folder = folder_of(workspace, snapshot)
            first = git_line(folder) if folder else None
        git = " · ".join(part for part in (first, changes) if part)
        if git == MAIN_BRANCH:
            git = ""                                            # nothing to act on
        out[("workspace", workspace["workspace_id"])] = wanted_or_set(tokens, {DETAIL: under(character, git)})
    return {key: value for key, value in out.items() if value}


def fade(snapshot, want, awake, ages):
    """Make each agent asleep one gray line, in `want` ({key: {token: text}}, every line set).

    FADED takes the place of line 1, with the age, and line 2 and the subagents
    go. A line 3 stays: it has something to say. Any other pane loses a FADED it has."""
    asleep = {agent["pane_id"] for agent in snapshot.get("agents") or [] if status_of(agent, awake) == "idle"}
    for entry in (snapshot.get("agents") or []) + (snapshot.get("panes") or []):
        pane, have = entry["pane_id"], entry.get("tokens") or {}
        lines = want.setdefault(("pane", pane), {})
        if pane not in asleep:
            lines.update(wanted_or_set(have, {FADED: None}))
        elif lines.get(TOKEN):
            age = " · " + age_text(ages[pane])
            room = VALUE_LIMIT - len(identity.TITLE_COLORS) - len(age)      # identity.apply's marker goes before it
            lines[FADED] = lines[TOKEN][:room].rstrip() + age
            for token in (TOKEN, DETAIL) + TREE:
                lines.pop(token, None)
            lines.update(wanted_or_set(have, dict.fromkeys((TOKEN, DETAIL) + TREE)))


def depth_of(row):
    """(is it a subagent's own subagent, the row without its depth mark)."""
    return (True, row[len(SUB):]) if row.startswith(SUB) else (False, row)


def trees(snapshot, choice, frame):
    """({("pane", id): {"tree1": text or None, ...}}, is any child working): each parent's children.

    Lines start under the parent's name, like line 2. A child wears the
    character a subagent gets under the choice, in its own state; the rest of
    the line has the parent's color. A subagent's own subagents hang one level
    deeper under it. None clears a line that is set and no longer wanted; a
    line that is neither is left out."""
    out, working = {}, False
    for pane in snapshot.get("panes") or []:
        tokens = pane.get("tokens") or {}
        rows = [tokens.get(name) for name in CHILDREN] if pane.get("agent") else []
        rows = [depth_of(row) for row in rows if row]
        character = character_for(choice, pane.get("agent") or "")
        child = character_for(choice, "subagent")
        lines = {}
        for n, (deeper, row) in enumerate(rows):
            state, _, name = row.partition(" ")
            deeper_after = [d for d, _ in rows[n + 1:]]
            subagent_after = False in deeper_after      # a subagent row, or `+N more`, is still to come
            # A row is the last of its group when no row of its depth follows
            # before one shallower. A deeper row carries its subagent's trunk
            # down while a subagent row is still to come.
            if deeper:
                branch = (TRUNK if subagent_after else GAP) + (BRANCH if deeper_after[:1] == [True] else LAST)
            else:
                branch = BRANCH if subagent_after else LAST
            shown = "+%s more" % name if state == "more" else face(child, state, frame) + " " + name
            lines[TREE[n]] = (indent(character) + branch + shown)[:VALUE_LIMIT].rstrip()
            working = working or state == "working"
        for name in TREE:
            if name not in lines and name in tokens:
                lines[name] = None
        if lines:
            out[("pane", pane["pane_id"])] = lines
    return out, working


# ---- branches ---------------------------------------------------------------
def git_reader(folder, timeout):
    """git(*args) in a folder: its output, or None when it fails. Never takes a lock."""
    def git(*args):
        done = subprocess.run(["git", "--no-optional-locks", "-C", folder, *args], capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
        return done.stdout.strip() if done.returncode == 0 else None
    return git


def git_line(folder, timeout=3.0):
    """"main ↑1 ↓2" for the repository a folder is in, or None if it is in none.

    Herdr's API does not carry the branch it shows, so this reads it. It only
    reads refs: no working-tree scan, and never index.lock."""
    git = git_reader(folder, timeout)
    branch = git("symbolic-ref", "--short", "-q", "HEAD") or git("rev-parse", "--short", "HEAD")   # a branch, else a detached commit
    if not branch:
        return None
    counts = (git("rev-list", "--left-right", "--count", "HEAD...@{upstream}") or "").split()
    ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 and all(c.isdigit() for c in counts) else (0, 0)
    return " ".join([branch] + ["↑%d" % ahead] * (ahead > 0) + ["↓%d" % behind] * (behind > 0))


MAIN_BRANCH = "main"         # where worktree work lands (docs/adr/0004)
# How a branch's reflog names a commit made on it ("commit: <subject>",
# "commit (amend): ..."); a rebase, merge, reset or pull makes none of its own.
OWN_COMMITS = ("commit", "cherry-pick", "revert")


def worktree_progress(checkout, timeout=3.0):
    """(commits on a worktree's branch that main does not have, has its work landed on main).

    Its work has landed when the branch is part of main (no commit of it is
    missing from main) and its reflog records a commit made on it. A fresh
    branch is part of main too, even after it catches up with main by a
    rebase or fast-forward, but has no work of its own.

    None outside a repository, or in one with no main branch. Reads refs
    and the branch's reflog only, like git_line."""
    git = git_reader(checkout, timeout)
    ahead = git("rev-list", "--count", MAIN_BRANCH + "..HEAD")
    if ahead is None:
        return None
    if int(ahead):
        return int(ahead), False
    branch = git("symbolic-ref", "-q", "HEAD")
    history = (git("log", "--walk-reflogs", "--format=%gs", branch) or "").splitlines() if branch else []
    return 0, any(entry.startswith(OWN_COMMITS) for entry in history)


def uncommitted(checkout, timeout=3.0):
    """Has a checkout changed or new files? None outside a repository. Takes no lock."""
    status = git_reader(checkout, timeout)("status", "--porcelain", "--untracked-files=normal")
    return None if status is None else bool(status)


def branch_of(line):
    """The branch (or detached commit) a git_line starts with; "" for no line."""
    return (line or "").split(" ")[0]


class GitWatch:
    """Reads each watched folder's branch, and each worktree checkout's progress and whether it is dirty, every few seconds, off the animation's thread."""

    def __init__(self, read=git_line, seconds=GIT_SECONDS, read_progress=worktree_progress):
        self.read, self.read_progress, self.seconds = read, read_progress, seconds
        self.folders, self.checkouts, self.new = frozenset(), frozenset(), threading.Event()
        self.lines, self.progress_at, self.dirty_at = {}, {}, {}
        threading.Thread(target=self.keep_looking, daemon=True).start()

    def watch(self, folders, checkouts=()):
        folders, checkouts = frozenset(folders), frozenset(checkouts)
        fresh = (folders - self.folders) or (checkouts - self.checkouts)
        self.folders, self.checkouts = folders, checkouts
        if fresh:
            self.new.set()                  # do not make a new workspace wait for the next round

    def line(self, folder):
        return self.lines.get(folder)

    def progress(self, checkout):
        return self.progress_at.get(checkout)

    def dirty(self, checkout):
        return self.dirty_at.get(checkout)

    def look(self):
        self.lines = self.read_all(self.read, self.folders, self.lines)
        self.progress_at = self.read_all(self.read_progress, self.checkouts, self.progress_at)
        self.dirty_at = self.read_all(uncommitted, self.checkouts, self.dirty_at)

    @staticmethod
    def read_all(read, folders, was):
        now = {}
        for folder in folders:
            try:
                now[folder] = read(folder)
            except (OSError, subprocess.SubprocessError, ValueError):
                now[folder] = was.get(folder)      # slow or failing just now: keep what was there
        return now

    def keep_looking(self):
        while True:
            self.new.clear()
            self.look()
            self.new.wait(self.seconds)


# ---- talking to Herdr -------------------------------------------------------
class HerdrError(Exception):
    pass


def call(socket_path, method, params, timeout=2.0):
    """One request over Herdr's socket: a line of JSON out, a line of JSON back."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(socket_path)
        sock.sendall((json.dumps({"id": PLUGIN_ID, "method": method, "params": params}) + "\n").encode())
        body = b""
        while b"\n" not in body:
            chunk = sock.recv(65536)
            if not chunk:
                raise OSError("Herdr closed the connection without answering " + method)
            body += chunk
    response = json.loads(body.split(b"\n", 1)[0])
    if response.get("error"):
        raise HerdrError("%s: %s" % (method, json.dumps(response["error"])))
    return response.get("result") or {}


def report(socket_path, key, tokens):
    """Set some of one pane's or workspace's tokens; a value of None clears that token."""
    kind, target = key
    params = {kind + "_id": target, "source": SOURCE, "tokens": tokens}
    if any(text is not None for text in tokens.values()):
        params["ttl_ms"] = TTL_MS[kind]
    call(socket_path, kind + ".report_metadata", params)


def name_agents(socket_path, names, snapshot, state_dir):
    """Give each agent that needs one its name."""
    for pane, name in names.due(snapshot).items():
        try:
            call(socket_path, "agent.rename", {"target": pane, "name": name})
            names.gave(pane, name)
        except (OSError, ValueError, HerdrError) as error:       # e.g. the agent is still starting
            names.refuse(pane, name)
            log(state_dir, "could not name %s %s: %s" % (pane, name, error))


# ---- the choice -------------------------------------------------------------
def write_setting(config_dir, name, text):
    """Replace the file `name` in the config folder in one step."""
    os.makedirs(config_dir, exist_ok=True)
    tmp = os.path.join(config_dir, name + ".tmp")
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, os.path.join(config_dir, name))


def read_choice(config_dir):
    try:
        with open(os.path.join(config_dir, "character")) as f:
            choice = f.read().strip()
    except OSError:
        return DEFAULT_CHOICE
    return choice if choice in CHOICES else DEFAULT_CHOICE


def write_choice(config_dir, choice):
    if choice not in CHOICES:
        raise SystemExit("faces: choose one of: " + ", ".join(CHOICES))
    write_setting(config_dir, "character", choice + "\n")


def read_minutes(config_dir):
    """How long an idle agent stays ready after you see it finished. 0: it sleeps at once."""
    try:
        with open(os.path.join(config_dir, "awake-minutes")) as f:
            minutes = float(f.read().strip())
    except (OSError, ValueError):
        return AWAKE_MINUTES
    return minutes if 0 <= minutes < float("inf") else AWAKE_MINUTES


def write_minutes(config_dir, text):
    try:
        minutes = float(text)
    except ValueError:
        minutes = -1
    if not 0 <= minutes < float("inf"):
        raise SystemExit("faces: awake takes a number of minutes, 0 or more")
    write_setting(config_dir, "awake-minutes", "%g\n" % minutes)


# The Agents panel: an inbox (every agent that has not settled, needs-you
# first) or Herdr's own list of all of them, grouped by space ([ui]
# agent_panel_sort). Herdr's "idle" is an agent at rest whose end you have
# seen; one you have not seen is "done". Herdr knows nothing of ready, asleep or
# settled, so the inbox reads them from the marks on each pane (rest_marks).
# Herdr keeps a view until its server exits, so `run` sets it again on a new
# server.
VIEWS = ("inbox", "all")
VIEW_SOURCE = "plugin:" + PLUGIN_ID
INBOX = {
    "source": VIEW_SOURCE,
    "filter": {"op": "not", "filter": {"op": "any", "filters": [
        {"op": "all", "filters": [{"op": "eq", "field": "status", "value": "idle"},
                                  {"op": "eq", "field": {"token": ASLEEP}, "value": "settled"}]},
        {"op": "all", "filters": [{"op": "not", "filter": {"op": "eq", "field": "status", "value": "working"}},
                                  {"op": "eq", "field": {"token": ASLEEP}, "value": "dealt"}]}]}},
    "sort": [{"field": {"token": REST}, "order": "desc"}, {"field": "attention", "order": "desc"},
             {"field": "workspace_order", "order": "asc"}, {"field": "pane_order", "order": "asc"}],
}


def panel_label(snapshot, awake, why=None, dealt=frozenset()):
    """The inbox's header: how many agents are in the most pressing state there
    is ("to review": those standing keeps awake, `why`), and how many are asleep, the settled ones too. Two counts fit beside
    "agents" in the sidebar's default width; the list shows the others."""
    states = [status_of(agent, awake) for agent in snapshot.get("agents") or []
              if agent.get("agent_status") == "idle" or agent["pane_id"] not in dealt]
    blocked = states.count("blocked")
    pressing = ((blocked, "needs you" if blocked == 1 else "need you"), (states.count("done"), "done"),
                (len(why or ()), "to review"), (states.count("working"), "working"))
    parts = ["%d %s" % (count, words) for count, words in pressing if count][:1]
    if "idle" in states:
        parts.append("%d asleep" % states.count("idle"))
    return " · ".join(parts) or "inbox"


def read_view(config_dir):
    try:
        with open(os.path.join(config_dir, "agents-view")) as f:
            view = f.read().strip()
    except OSError:
        return VIEWS[0]
    return view if view in VIEWS else VIEWS[0]


def write_view(config_dir, view):
    if view == "toggle":
        view = VIEWS[1 - VIEWS.index(read_view(config_dir))]
    if view not in VIEWS:
        raise SystemExit("faces: view takes one of: " + ", ".join(VIEWS + ("toggle",)))
    os.makedirs(config_dir, exist_ok=True)
    tmp = os.path.join(config_dir, "agents-view.tmp")
    with open(tmp, "w") as f:
        f.write(view + "\n")
    os.replace(tmp, os.path.join(config_dir, "agents-view"))


def show_view(socket_path, view, label):
    """Make the Agents panel the inbox, `label` in its header, or hand it back to Herdr's own order."""
    if view == "inbox":
        call(socket_path, "agent.view.set", dict(INBOX, label=label))
    else:
        call(socket_path, "agent.view.clear", {"source": VIEW_SOURCE})


def mark(socket_path, state_dir, pane, what):
    """Put one of MARKS on the agent in `pane`, for the running updater to read
    on its next look. A second "hold" takes the first away. Marks of agents
    that have gone go too."""
    agents = call(socket_path, "session.snapshot", {})["snapshot"].get("agents") or []
    here = {kept_as(agent): agent for agent in agents}
    who = next((who for who, agent in here.items() if agent["pane_id"] == pane), None)
    if not who:
        print("faces: no agent in this pane", file=sys.stderr)
        return 1
    path = marks_path(state_dir, socket_path)
    os.makedirs(state_dir, exist_ok=True)
    with open(path + ".lock", "w") as lock:                     # Herdr runs the presses side by side
        fcntl.flock(lock, fcntl.LOCK_EX)
        kept = load_marks(path)
        marks = {key: entry for key, entry in ((key, mark_on(agent, kept)) for key, agent in here.items()) if entry}
        if what == "hold" and marks.get(who, [None])[0] == "hold":
            del marks[who]
        elif what == "hold" or here[who].get("agent_status") != "working":     # at work there is nothing to deal with
            marks[who] = [what, here[who].get("state_change_seq", 0), *filter(None, [session_of(here[who])])]
        write_json(path, marks)
    return 0


def marks_path(state_dir, socket_path):
    return os.path.join(state_dir, "marks-%s.json" % session_key(socket_path))


def config_dir():
    """The plugin's config folder. Herdr passes it to plugin commands; the picker asks Herdr."""
    known = os.environ.get("HERDR_PLUGIN_CONFIG_DIR")
    if known:
        return known
    from herdr_cli import herdr_binary
    found = subprocess.run([herdr_binary(), "plugin", "config-dir", PLUGIN_ID], capture_output=True, text=True)
    if found.returncode != 0 or not found.stdout.strip():
        raise SystemExit("faces: the plugin is not linked (herdr plugin link ~/.config/herdr/faces)")
    return found.stdout.strip()


# ---- run --------------------------------------------------------------------
def session_key(socket_path):
    """A short name for the Herdr session a socket belongs to."""
    return hashlib.sha1(socket_path.encode()).hexdigest()[:12]


def log(state_dir, message):
    path = os.path.join(state_dir, "faces.log")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 100_000:
            os.replace(path, path + ".1")
        with open(path, "a") as f:
            f.write("%s pid %d: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), message))
    except OSError:
        pass


def run(socket_path, config, state_dir, sleep=time.sleep, clock=time.monotonic, git=None, now=time.time):
    os.makedirs(state_dir, exist_ok=True)
    # One updater per server: sessions have their own sockets and share this folder.
    with open(os.path.join(state_dir, "run-%s.lock" % session_key(socket_path)), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0                            # another copy is already at work
        return keep_current(socket_path, config, state_dir, sleep, clock, git or GitWatch(), now)


def keep_current(socket_path, config, state_dir, sleep, clock, git, now=time.time):
    log(state_dir, "started for " + socket_path)
    sent, frame, failures, last_socket_id, shown_view = {}, 0, 0, None, None
    # Sessions can reuse workspace and pane ids: keep separate files per socket.
    session = session_key(socket_path)
    colors = TitleColors(os.path.join(config, "workspace-colors-%s.json" % session))
    awake = Awake(os.path.join(state_dir, "awake-%s.json" % session), now)
    since = Ages(os.path.join(state_dir, "since-%s.json" % session), now)
    names = AgentNames(os.path.join(state_dir, "names-%s.json" % session))
    renewed = {kind: clock() for kind in REFRESH_SECONDS}
    while True:
        started = clock()
        try:
            # A restarted server makes a new socket file and holds none of the tokens sent to the old one.
            socket_file = os.stat(socket_path)
            socket_id = (socket_file.st_ino, socket_file.st_ctime_ns)
            if socket_id != last_socket_id:
                last_socket_id, sent, shown_view = socket_id, {}, None
                names.retry()
            snapshot = call(socket_path, "session.snapshot", {})["snapshot"]
            failures = 0
        except (OSError, ValueError, KeyError, HerdrError) as error:
            failures += 1
            if failures >= GIVE_UP_AFTER:
                log(state_dir, "stopping, Herdr is not answering: %s" % error)
                return 0
            sleep(IDLE_SECONDS)
            continue
        choice, view = read_choice(config), read_view(config)
        ages = since.update(snapshot, awake.rested)
        up = awake.update(snapshot, read_minutes(config) * 60, since.finished)
        up, why, dealt = standing(snapshot, up, load_marks(marks_path(state_dir, socket_path)), git)
        label = panel_label(snapshot, up, why, dealt) if view == "inbox" else None
        if (view, label) != shown_view:
            try:
                show_view(socket_path, view, label)
                shown_view = (view, label)
            except (OSError, ValueError, HerdrError) as error:
                log(state_dir, "could not set the agents panel to %s: %s" % (view, error))
        faces, working = wanted(snapshot, choice, frame, up, git.line)
        workspaces = snapshot.get("workspaces") or []
        git.watch(filter(None, (folder_of(w, snapshot) for w in workspaces)), filter(None, map(linked_checkout, workspaces)))
        want = {key: {TOKEN: text} for key, text in faces.items()}
        branches, children_working = trees(snapshot, choice, frame)
        working = working or children_working
        for key, lines in list(described(snapshot, choice, git.line, up, git.progress, ages, why).items()) + list(branches.items()):
            want.setdefault(key, {}).update(lines)
        fade(snapshot, want, up, ages)
        want = identity.apply(snapshot, want, colors.assign(workspaces))
        for key, marks in rest_marks(snapshot, up, awake.rested, now(), dealt).items():
            want.setdefault(key, {}).update(marks)
        due = {kind for kind, since in renewed.items() if clock() - since >= REFRESH_SECONDS[kind]}   # renew before the deadline
        for kind in due:
            renewed[kind] = clock()
        for key, tokens in want.items():
            # Not a token that is neither wanted nor to be cleared: its pane has lost it, so it may be sent again.
            have = sent[key] = {token: text for token, text in sent.get(key, {}).items() if token in tokens}
            changed = {token: text for token, text in tokens.items()
                       if token not in have or have[token] != text or (key[0] in due and text is not None)}
            if not changed:
                continue
            try:
                report(socket_path, key, changed)
                sent[key] = dict(have, **changed)
            except (OSError, ValueError, HerdrError) as error:   # e.g. the pane closed a moment ago
                sent.pop(key, None)
                log(state_dir, "could not set %s %s: %s" % (key[0], key[1], error))
        for key in [k for k in sent if k not in want]:
            del sent[key]
        if "pane" in due:
            names.retry()
        name_agents(socket_path, names, snapshot, state_dir)     # last: a slow answer must not hold up the faces
        if working:
            frame += 1
        sleep(max(0.05, (FRAME_SECONDS if working else IDLE_SECONDS) - (clock() - started)))


# ---- choosing ---------------------------------------------------------------
def legend():
    """What the faces in each row of the table are, in their order."""
    return "faces: " + ", ".join(FACE_LABELS[which] for which in FACES)


def table():
    """One line per choice: every face, as it will look in the sidebar."""
    lines = []
    for choice in CHOICES:
        if choice == "mixed":
            shown = "  ".join(face(c, "working") for c in ("byte", "wisp"))
            lines.append((choice, "Mixed", shown, "Byte for Pi, Wisp for every other agent"))
            continue
        c = CHARACTERS[choice]
        lines.append((choice, c["title"], "  ".join(face(choice, s) for s in FACES), c["about"]))
    return lines


def pick(config):
    current = read_choice(config)
    rows = ["%s\t%s %-6s %s   %s" % (key, "●" if key == current else " ", title, faces, about) for key, title, faces, about in table()]
    if shutil.which("fzf"):
        picked = subprocess.run(
            # Tab and Shift-Tab move down and up, as Ctrl-j/k do (prefix i's popup need not have fish's FZF_DEFAULT_OPTS).
            ["fzf", "--delimiter=\t", "--with-nth=2..", "--reverse", "--no-info", "--no-sort", "--bind=tab:down,btab:up",
             "--prompt=sidebar character > ",
             "--header=%s   (● is the current one)" % legend()],
            input="\n".join(rows), stdout=subprocess.PIPE, text=True)   # fzf draws on the terminal itself
        if picked.returncode != 0 or not picked.stdout.strip():
            return 0                             # Esc: leave it as it is
        choice = picked.stdout.split("\t", 1)[0]
    else:
        for number, row in enumerate(rows, 1):
            print("%d) %s" % (number, row.split("\t", 1)[1]))
        answer = input("number > ").strip()
        if not answer.isdigit() or not 1 <= int(answer) <= len(rows):
            return 0
        choice = CHOICES[int(answer) - 1]
    write_choice(config, choice)
    return 0


def main(argv):
    command = argv[1] if len(argv) > 1 else "run"
    if command == "run" or command in MARKS:
        socket_path = os.environ.get("HERDR_SOCKET_PATH")
        state_dir = os.environ.get("HERDR_PLUGIN_STATE_DIR")
        if not socket_path or not state_dir:
            raise SystemExit("faces: %s is started by Herdr (it needs HERDR_SOCKET_PATH and HERDR_PLUGIN_STATE_DIR)" % command)
        if command in MARKS:
            return mark(socket_path, state_dir, os.environ.get("HERDR_PANE_ID"), command)
        return run(socket_path, config_dir(), state_dir)
    if command == "pick":
        return pick(config_dir())
    if command == "set" and len(argv) == 3:
        write_choice(config_dir(), argv[2])
        return 0
    if command == "awake" and len(argv) == 3:
        write_minutes(config_dir(), argv[2])
        return 0
    if command == "view" and len(argv) == 3:
        write_view(config_dir(), argv[2])
        return 0
    if command == "show":
        current = read_choice(config_dir())
        for key, title, faces, about in table():
            print("%s %-6s %s   %s" % ("●" if key == current else " ", title, faces, about))
        print("ready for %g minutes after you see an agent finished, then asleep" % read_minutes(config_dir()))
        print("agents panel: %s" % read_view(config_dir()))
        return 0
    if command == "rules":
        # The same workspace color on every line; Spaces has the first two. The gray
        # line of an agent asleep (FADED) has one color and no rules.
        print("\n\n".join(identity.rules(token) for token in ("$face", "$detail", "$note", "$alert") + tuple("$" + t for t in TREE)))
        return 0
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
