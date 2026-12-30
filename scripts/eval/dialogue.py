"""Dialogue on the real model: how long the player waits, and what reaches the box.

Each case is one turn of a conversation, its system prompt built by `DialogueManager` and
its reply streamed exactly as the game does, then judged as the game judges a turn. The
wait is counted without `warm_for`, so it is the worst a player sees. The replies are in
the log: a number says how fast a model talks, only reading them says how well.

    uv run python scripts/eval/dialogue.py [--runs 3] [--ref HEAD] [--model models/other.gguf]
"""

import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner

CONTEXT = (
    "The game takes place in a fog-shrouded valley where the old roads are watched by bandits "
    "and every village keeps a bell to ring when the wolves come down"
)

# (who is spoken to, whether they are a merchant, the conversation so far, whether it is over)
CASES = [
    ("Bran Holloway", False, "Player: Hi!", False),
    ("Mira Ashdown", True, "Player: Hi!", False),
    ("Odo Fenwick", False, "NPC: The mist is thick this morning.\nPlayer: Do you need help with anything?", False),
    ("Kestrel Vane", False, "NPC: Good day, traveler.\nPlayer: Which way to the nearest village?", False),
    ("Tamsin Reed", True, "NPC: Welcome, have a look around.\nPlayer: What do you sell?", False),
    (
        "Hugh Marlowe",
        False,
        "NPC: Wolves took three of my sheep. Kill four of them and I'll pay you 30 gold.\n"
        "Player: Deal, I'll hunt them.",
        False,
    ),
    ("Isolde Wren", False, "NPC: Safe travels, friend.\nPlayer: Goodbye!", True),
    ("Perrin Holt", False, "NPC: That is all I know about it.\nPlayer: Thanks for everything, farewell.", True),
]


def _system_prompt(name: str, merchant: bool) -> str:
    from llm.dialogue_manager import DialogueManager

    nothing = lambda: ""  # noqa: E731
    npc = SimpleNamespace(
        name=name,
        is_merchant=merchant,
        shop_ready=False,
        haggled=False,
        has_active_quest=False,
        is_greeter=False,
        temperament_descriptor=nothing,
        affinity_descriptor=nothing,
    )
    manager = DialogueManager.__new__(DialogueManager)
    manager.quest_system = SimpleNamespace(player=SimpleNamespace(stats=SimpleNamespace(persuasion_descriptor=nothing)))
    return manager._build_system_prompt(npc, CONTEXT, False)


def _reply(conversation: str, system_prompt: str) -> tuple[str, float, float]:
    """The reply as streamed, the wait for its first word and for the whole of it."""
    import core.constants as c
    from llm.dialogue_manager import DIALOGUE_STOPS
    from llm.llm_request_queue import generate_response_stream_queued

    start = time.monotonic()
    first = None
    text = ""
    for text in generate_response_stream_queued(
        conversation + "\nNPC:",
        system_prompt,
        "Continuing conversation",
        max_tokens=c.Hyperparameters.DIALOGUE_MAX_TOKENS,
        stop=DIALOGUE_STOPS,
    ):
        if first is None and text.strip():
            first = time.monotonic() - start
    total = time.monotonic() - start
    return text.strip(), total if first is None else first, total


def measure(runs: int) -> dict:
    from llm.dialogue_manager import DialogueManager, _strip_placeholders

    # The first generation pays for the card waking up, which is no line's own cost.
    _reply("Player: Hi!", "You are a villager.")
    firsts, totals, judged = [], [], []
    empty = bracketed = ending_right = 0
    for run in range(runs):
        for name, merchant, conversation, over in CASES:
            system_prompt = _system_prompt(name, merchant)
            text, first, total = _reply(conversation, system_prompt)
            shown = _strip_placeholders(text)
            player_line = conversation.rsplit("Player: ", 1)[1]
            start = time.monotonic()
            verdict = DialogueManager._read_turn(system_prompt, f"{conversation}\nNPC: {shown}", player_line, shown)
            judged.append(time.monotonic() - start)
            firsts.append(first)
            totals.append(total)
            empty += not shown
            bracketed += shown != text
            ended = verdict.get("end") == "yes"
            ending_right += ended == over
            runner.record(
                {
                    "case": f"{name}: {player_line}",
                    "reply": text,
                    "first": round(first, 2),
                    "seconds": round(total, 2),
                    "mood": verdict["mood"],
                    "ended": ended,
                }
            )
            print(f"run {run + 1}/{runs} {name}: {first:.1f}s, {total:.1f}s {shown!r}")

    def mean(values):
        return round(sum(values) / len(values), 2)

    turns = runs * len(CASES)
    return {
        "seconds to the first word": mean(firsts),
        "seconds to the whole reply": mean(totals),
        "seconds to judge the turn": mean(judged),
        "over or not, right": f"{ending_right}/{turns}",
        "empty reply": empty,
        "reply with stray brackets": bracketed,
    }


if __name__ == "__main__":
    sys.exit(runner.main("dialogue", measure))
