"""The name Herdr has for each agent (`herdr agent rename`): its task.

Herdr itself shows this name nowhere. The Moshi app does: with its setting
"Use tab names" on, its list of agents has the name in bold, and "pi" on every
row for agents that have none.

Herdr drops a name when the agent exits or its session is another one. Here one
is taken away only when its agent's new task has nothing to make a name of.
"""
import re
import unicodedata

from kept import load_times, save_times

NAME_LIMIT = 32              # Herdr takes ^[a-z][a-z0-9_-]{0,31}$, once in a session


def name_for(task):
    """A task written as Herdr takes a name; "" when no letter or digit of it is one Herdr takes."""
    plain = unicodedata.normalize("NFKD", task or "").encode("ascii", "ignore").decode().lower()
    name = re.sub(r"[^a-z0-9_]+", "-", plain).strip("-_")
    if name and not name[0].isalpha():
        name = "task-" + name
    return name[:NAME_LIMIT].rstrip("-_")


def numbered(name, number):
    """The name of the `number`th agent on one task: `ci`, `ci-2`, `ci-3`."""
    if number == 1:
        return name
    end = "-%d" % number
    return name[:NAME_LIMIT - len(end)].rstrip("-_") + end


def known_by(agent):
    """What a given name is kept under: the terminal alone, as a pane that moves to another space gets a new id."""
    return agent.get("terminal_id") or agent["pane_id"]


class AgentNames:
    """Which agents to name, and which names are this updater's to change.

    A name that someone gave an agent stays, unless it is the task's own: that
    one follows the task, as those given here do. They are kept in a file, for a
    restarted updater, while their agent has them."""

    def __init__(self, path):
        self.path, self.refused, self.who, self.tasks = path, {}, {}, {}
        # {agent (known_by): [the name it was given here, its task's own name then]}
        # A file from before known_by has the pane in front of the terminal.
        self.given = {who.split(" ")[-1]: entry for who, entry in load_times(path).items() if isinstance(entry, list) and len(entry) == 2}

    def due(self, snapshot):
        """{pane id: the name its agent should get now, None for none}."""
        agents = snapshot.get("agents") or []
        taken = {a["name"] for a in agents if a.get("name")}
        self.who = {a["pane_id"]: known_by(a) for a in agents}
        given = {known_by(a): self.given[known_by(a)] for a in agents if a.get("name") and self.given.get(known_by(a), [None])[0] == a["name"]}
        due = {}
        for agent in agents:
            pane, who, has = agent["pane_id"], known_by(agent), agent.get("name")
            task = (agent.get("tokens") or {}).get("topic")
            name = self.tasks[pane] = name_for(task)
            if has and has == name:
                given[who] = [has, name]        # whoever gave it
            if has and who not in given or not task:
                continue                        # someone's own, or no task yet
            if has and name and given[who][1] == name:
                continue                        # the task's, or of a further agent on it
            new = None
            if name:
                number = 1
                while numbered(name, number) in taken:
                    number += 1
                new = numbered(name, number)
                taken.add(new)
            if new != has and (who not in self.refused or self.refused[who] != new):
                due[pane] = new
        self.keep(given)
        return due

    def gave(self, pane, name):
        who = self.who.get(pane, pane)
        given = {key: entry for key, entry in self.given.items() if key != who}
        if name:
            given[who] = [name, self.tasks.get(pane, name)]
        self.keep(given)

    def refuse(self, pane, name):
        """Herdr did not take it: leave it until `retry`."""
        self.refused[self.who.get(pane, pane)] = name

    def retry(self):
        self.refused.clear()

    def keep(self, given):
        if given != self.given:
            self.given = given
            save_times(self.path, given)
