"""Which of two copies of a project is newer.

A project can exist more than once: the working folder, its copy in cold storage (cold.py) and the
copy kept on this computer for work without the footage (library.py). Every change of params or edits
stamps the plan ("edited", seconds since 1970); opening a folder does not. When two copies meet, the
one edited last wins. Edits made only in the other one are not lost: that version is put into the
change log, one step before the newest, so undo goes back to it.

base is "edited" at the time both copies were the same. With it a copy that was not touched since then
never wins, even if the clocks of two computers disagree.
"""
import copy
import json
import time
from pathlib import Path

from . import disk, segment

SAME = 1e-5         # s: "edited" of the same version after a trip through JSON


def stamp(plan, history, path):
    """When the params or edits were last changed; plans before this field: from the change log."""
    try:
        return float(plan["edited"])
    except (KeyError, TypeError, ValueError):
        pass
    try:
        return float(history["items"][history["pos"]]["t"])
    except (KeyError, TypeError, ValueError, IndexError):
        pass
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return 0.0


def _state(plan):
    """What makes two versions different: not when they were computed or where the folder was."""
    params = {**segment.DEFAULTS, **{k: v for k, v in (plan.get("params") or {}).items() if k in segment.DEFAULTS}}
    edits = {}
    for c in plan.get("clips") or []:
        e = {k: v for k, v in (c.get("edits") or {}).items() if v}
        if e:
            edits[c["stem"]] = e
    return dict(params={k: round(float(v), 9) for k, v in params.items()}, edits=edits,
                export=plan.get("export") or {}, subfolders=bool(plan.get("subfolders")))


def read(plan_path, history_path):
    """{plan, history, edited, state} or None when there is no (readable) plan."""
    try:
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
        state = _state(plan)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (ValueError, AttributeError, KeyError, TypeError):
        return None
    try:
        history = json.loads(Path(history_path).read_text(encoding="utf-8"))
        history["items"][history["pos"]]["state"]
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        history = None
    return dict(plan=plan, history=history, edited=stamp(plan, history, plan_path), state=state)


def newest(a, b, base=None):
    """(the version to go on with, the other one when it has edits of its own, else None).
    Of two equal versions the first is taken."""
    if a is None or b is None:
        return a or b, None
    if a["state"] == b["state"]:
        return a, None
    new, old = (a, b) if a["edited"] >= b["edited"] else (b, a)
    if base is not None:
        touched = [abs(v["edited"] - base) > SAME for v in (new, old)]
        if touched == [True, False]:
            return new, None
        if touched == [False, True]:
            return old, None
    return new, old


def untouched(v):
    """Whether a version has nothing of the user's: no edits, all params as they come."""
    return not v["state"]["edits"] and v["state"]["params"] == _state({})["params"]


def undo_state(v):
    """A version as an entry of the change log holds it (history.py)."""
    if v["history"]:
        return copy.deepcopy(v["history"]["items"][v["history"]["pos"]]["state"])
    from .project import empty_edits
    return dict(params=dict(v["state"]["params"]),
                edits={k: {**empty_edits(), **copy.deepcopy(e)} for k, e in sorted(v["state"]["edits"].items())})


def write(v, plan_path, history_path, other=None, folder_id=None):
    """Write a version to its two files; other: the version that lost, kept in the change log."""
    plan = dict(v["plan"], edited=v["edited"])
    if folder_id:
        plan["folder_id"] = folder_id
    history = v["history"]
    if other:
        entry = lambda t, label, x: dict(t=t, label=label, stem=None, state=undo_state(x))
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(other["edited"]))
        items = history["items"][:history["pos"] + 1] if history else []
        items = items + [entry(other["edited"], f"Other copy of this project, edited {when}", other),
                         entry(time.time(), "Newest copy of this project", v)]
        history = dict(pos=len(items) - 1, items=items)
    Path(history_path).parent.mkdir(exist_ok=True)      # the project folder itself must be there
    if history:
        disk.replace_text(history_path, json.dumps(history, ensure_ascii=False))
    disk.replace_text(plan_path, json.dumps(plan, ensure_ascii=False, indent=1))
