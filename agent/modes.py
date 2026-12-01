"""Mode definitions: which prompt and which tools each CLI mode gets."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Mode:
    """A Cram mode.

    `tools` is the complete allow-list: the agent has no other tools (no file
    writing, no shell). `needs_approval` lists tools that ask before running.
    """

    name: str
    tools: tuple[str, ...]
    needs_approval: tuple[str, ...] = ()
    description: str = ""


MATERIALS = ("list_materials", "search_materials", "read_document")
MEMORY = ("save_note", "get_notes", "get_weak_topics")
CANVAS_READ = ("canvas_list_courses", "canvas_get_assignments", "canvas_get_upcoming", "canvas_get_rubric")

MODES: dict[str, Mode] = {
    "chat": Mode("chat", tools=("get_current_time", *CANVAS_READ, *MATERIALS, *MEMORY),
                 description="General questions and testing"),
    "today": Mode("today", tools=("get_current_time", "canvas_get_upcoming", "canvas_get_assignments",
                                  "canvas_list_courses"),
                  description="Prioritized plan from Canvas deadlines"),
    "plan": Mode("plan", tools=("get_current_time", "canvas_list_courses", "canvas_get_due_between",
                                "canvas_get_syllabus", "canvas_get_assignments", "search_materials",
                                "read_document", "build_schedule"),
                 description="Calendar of what to work on each day between two dates"),
    "study": Mode("study", tools=(*MATERIALS, *MEMORY, "canvas_get_assignments"),
                  description="Study guides and practice questions from your materials"),
    "quiz": Mode("quiz", tools=(*MATERIALS, *MEMORY, "log_quiz_result"),
                 description="Interactive quiz with weak-topic tracking"),
    "feedback": Mode("feedback",
                     tools=("read_student_file", "run_code", "canvas_list_courses", "canvas_get_assignments",
                            "canvas_get_rubric", "search_materials", "save_note"),
                     needs_approval=("run_code",),
                     description="Feedback on your own code or draft (no rewrites)"),
}


def get_mode(name: str) -> Mode:
    """Look up a mode by name."""
    try:
        return MODES[name]
    except KeyError:
        raise ValueError(f"Unknown mode '{name}'. Available: {', '.join(MODES)}") from None
