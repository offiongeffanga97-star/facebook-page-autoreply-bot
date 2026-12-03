"""Owner's reply FORMAT as an adaptive guide (mode: adaptive).

The steps are NOT a script. Every reply first answers what the customer actually said. Only when the
conversation warrants it, the reply may also weave in the NEXT pending step. Progress is stored per thread.
The LLM judges readiness; code enforces the guard-rails (never on the first reply, defer when the customer is
upset or off-topic, at most one new step per reply, steps in order unless a non-required step is skipped,
never repeat a completed step).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

UPSET_EMOTIONS = {"angry", "frustrated", "sad", "worried", "distressed", "urgent"}


class FormatError(Exception):
    pass


@dataclass
class Step:
    id: str
    goal: str
    example: str = ""
    advance_when: str = ""
    required: bool = True


@dataclass
class ReplyFormat:
    steps: list[Step] = field(default_factory=list)
    strict_wording: bool = False
    max_steps_per_reply: int = 1
    never_on_first_reply: bool = True
    max_off_format_streak: int = 2
    resume_format: bool = True

    def ids(self) -> list[str]:
        return [s.id for s in self.steps]

    def by_id(self, sid: str) -> Step | None:
        return next((s for s in self.steps if s.id == sid), None)

    def pending(self, done: list[str]) -> list[Step]:
        return [s for s in self.steps if s.id not in done]

    def candidates(self, done: list[str]) -> list[Step]:
        """The next pending step, plus any later ones reachable by skipping NON-required steps only."""
        out: list[Step] = []
        for s in self.pending(done):
            out.append(s)
            if s.required:
                break
        return out


def _parse_steps(items) -> list[Step]:
    if not isinstance(items, list):
        raise FormatError("reply_format.steps must be a list")
    steps, seen = [], set()
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise FormatError(f"reply_format step #{i} must be a mapping")
        sid = str(it.get("id") or f"step{i}").strip()
        goal = str(it.get("goal") or it.get("content") or "").strip()
        if not goal:
            raise FormatError(f"reply_format step '{sid}' needs a goal (or content)")
        if sid in seen:
            raise FormatError(f"duplicate reply_format step id '{sid}'")
        seen.add(sid)
        steps.append(Step(sid, goal, str(it.get("example") or "").strip(),
                          str(it.get("advance_when") or "").strip(), bool(it.get("required", True))))
    return steps


def load_format(cfg: dict, base_dir: Path) -> ReplyFormat | None:
    """Return the ReplyFormat if reply_format.enabled, else None. A non-empty steps_file overrides inline steps."""
    if not cfg or not cfg.get("enabled"):
        return None
    if str(cfg.get("mode", "adaptive")) != "adaptive":
        raise FormatError("reply_format.mode must be 'adaptive'")
    items = cfg.get("steps") or []
    sf = cfg.get("steps_file")
    if sf:
        p = Path(sf) if Path(sf).is_absolute() else Path(base_dir) / sf
        if p.exists():
            loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            file_steps = loaded.get("steps") if isinstance(loaded, dict) else loaded
            if file_steps:
                items = file_steps
    steps = _parse_steps(items)
    if not steps:
        raise FormatError("reply_format is enabled but has no steps")
    return ReplyFormat(steps=steps, strict_wording=bool(cfg.get("strict_wording", False)),
                       max_steps_per_reply=1,  # one step per reply is the supported maximum
                       never_on_first_reply=bool(cfg.get("never_on_first_reply", True)),
                       max_off_format_streak=max(1, int(cfg.get("max_off_format_streak", 2))),
                       resume_format=bool(cfg.get("resume_format", True)))


@dataclass
class Gate:
    allowed: bool          # may this reply introduce a step?
    code: str              # ok | done | first | upset | offtopic
    reason: str = ""
    resume_due: bool = False   # off-format streak hit the max: steer back to the pending step now


def resume_due(fmt: ReplyFormat, streak: int, done: list[str]) -> bool:
    return fmt.resume_format and streak >= fmt.max_off_format_streak and bool(fmt.pending(done))


def step_gate(fmt: ReplyFormat, *, bot_replies_so_far: int, emotion: str, on_topic: bool,
              done: list[str], off_streak: int = 0) -> Gate:
    """May this reply introduce a step at all? Safety/upset always wins; resume overrides first-reply/off-topic."""
    if not fmt.pending(done):
        return Gate(False, "done", "all steps completed")
    if emotion in UPSET_EMOTIONS:
        return Gate(False, "upset", f"customer seems {emotion}: defer, no steering")
    due = resume_due(fmt, off_streak, done)
    if due:
        return Gate(True, "ok", resume_due=True)
    if fmt.never_on_first_reply and bot_replies_so_far < 1:
        return Gate(False, "first", "first reply: just answer")
    if not on_topic:
        return Gate(False, "offtopic", "customer is on another topic: defer")
    return Gate(True, "ok")


def next_streak(streak: int, gate: Gate, *, on_format: bool) -> int:
    """On-format replies reset the counter. Off-format replies count, except deliberate deferrals
    (first reply, upset customer, all steps done)."""
    if on_format:
        return 0
    if gate.code in ("first", "upset", "done"):
        return streak
    return streak + 1


def validate_advance(fmt: ReplyFormat, done: list[str], advanced, *, allowed: bool) -> str | None:
    """None if OK, else a short error. At most one new step, the next in order or an allowed skip."""
    if advanced is None or advanced == "":
        return None
    if not isinstance(advanced, str):
        return "advanced_step_id must be a single step id or null (max one step per reply)"
    if not allowed:
        return "no step may be introduced in this reply"
    if fmt.by_id(advanced) is None:
        return f"unknown step id '{advanced}'"
    if advanced in done:
        return f"step '{advanced}' was already completed; never repeat steps"
    if advanced not in [s.id for s in fmt.candidates(done)]:
        return f"step '{advanced}' is out of order; the next step is '{fmt.candidates(done)[0].id}'"
    return None


def format_prompt(fmt: ReplyFormat, done: list[str], gate: Gate, streak: int = 0) -> str:
    allowed, why_not = gate.allowed, gate.reason
    wording = ("Use the example wording closely." if fmt.strict_wording
               else "Use your own words, in the persona's voice; the example wording is only a guide.")
    head = ("OWNER'S CONVERSATION GUIDE (adaptive, not a script)\n"
            "Always answer what the customer actually said first, naturally and in character. "
            "The guide below is a sequence the owner wants moved forward gently over the whole conversation.\n")
    if not allowed:
        return head + f"For THIS reply, do NOT introduce any guide step ({why_not}). Set advanced_step_id to null.\n"
    cands = fmt.candidates(done)
    lines = []
    for i, s in enumerate(cands):
        tag = "NEXT" if i == 0 else "only if the earlier ones are clearly irrelevant (they are optional)"
        lines.append(f'- id "{s.id}" [{tag}]: {s.goal}'
                     + (f'\n    example wording: "{s.example}"' if s.example else "")
                     + (f"\n    move to this step when: {s.advance_when}" if s.advance_when else ""))
    body = f"Completed so far: {', '.join(done) or 'none'}.\nCandidate step(s):\n" + "\n".join(lines) + "\n"
    if gate.resume_due:
        body += (f"The conversation has been off the guide for {streak} replies. Answer what they said, then steer "
                 "back naturally to the NEXT step in the same reply (on_format true and advanced_step_id set).\n")
    else:
        body += ("Introduce AT MOST ONE step, and only if it fits naturally right now and its condition is met; "
                 "otherwise just answer and set advanced_step_id to null (on_format false). You may also reply "
                 "fully off-guide (small talk, a joke, an emotional moment, an unrelated question): "
                 "on_format false, advanced_step_id null.\n")
    return head + body + ("Never force a step, never repeat a completed step, never mention that there is a guide. "
                          + wording + "\n")
