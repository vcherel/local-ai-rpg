"""Random playthroughs: somebody pressing everything, checked as they go.

`smoke.py` stands still and looks at the world. This one plays it badly: it walks, swings,
talks, clicks through every menu, jumps across the map, takes one quest of each type, dies,
and halfway through saves and loads. `smoke.check` and the checks below run every 60 frames,
and an exception is a finding rather than the end of the run. Each seed plays in its own
throwaway copy, several at once, answered by `llm/offline.py`.

    uv run python scripts/verify/fuzz.py [--seeds 1 2 3] [--frames 2400] [--ref HEAD]

Not in the pre-push hook: a new seed can find an old bug, which should not block a push.
A finding prints the frame it was first seen on, to be reproduced and then staged in
`staged.py`. Exits non-zero if any seed found something.
"""

import argparse
import collections
import faulthandler
import os
import random
import subprocess
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harness
from sandbox import child_env, sandbox

FRAME_MS = 25
CHECK_EVERY = 60
QUESTS_AT = 400
# A frame that takes this long is a freeze: the seed stops there and prints its stack.
FREEZE_S = 20
# What `time.time` starts from, so anger and restocking run on the frames like the rest.
EPOCH = 1_800_000_000

GEAR = (
    "Iron Sword", "Hunting Bow", "Spear", "War Hammer", "Fire Staff", "Frost Staff", "Storm Staff",
    "Dagger", "Battle Axe", "Quarterstaff", "Crossbow", "Scythe", "Wooden Shield", "Leather Armor",
    "Silver Ring", "Healing Potion", "Swiftness Potion", "Strength Potion", "Arrows", "Grenade", "Mine",
)  # fmt: skip
LINES = ("Hello", "yes I will do it", "can I get a discount?", "sorry, I apologise", "goodbye", "you fool")


class Keys:
    """What `pygame.key.get_pressed` answers."""

    def __init__(self):
        self.down = set()

    def __getitem__(self, key):
        return key in self.down

    def __iter__(self):
        """Nothing held, for the dialogue box, which counts through every key there is."""
        return iter(())


class Player:
    """The hands on the keyboard. Its own random stream, so what it does is not a function of
    what the world rolled."""

    def __init__(self, seed):
        import pygame

        self.rng = random.Random(seed * 7 + 1)
        self.keys = Keys()
        self.mouse = (0, 0)
        pygame.key.get_pressed = lambda: self.keys
        pygame.mouse.get_pos = lambda: self.mouse

    def press(self, key, text=""):
        import pygame

        for kind in (pygame.KEYDOWN, pygame.KEYUP):
            pygame.event.post(pygame.event.Event(kind, key=key, unicode=text, mod=0, scancode=0))

    def click(self, button, pos):
        import pygame

        for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
            pygame.event.post(pygame.event.Event(kind, button=button, pos=pos))

    def act(self, game, frame):
        import core.constants as c

        self.mouse = (self.rng.randrange(c.Screen.WIDTH), self.rng.randrange(c.Screen.HEIGHT))
        if game.dialogue_manager.active:
            self.talk()
        elif any(menu.active for menu in game.menus):
            self.use_menu()
        else:
            self.play(game, frame)

    def talk(self):
        import pygame

        roll = self.rng.random()
        if roll < 0.2:
            for char in self.rng.choice(LINES):
                self.press(ord(char.lower()), char)
            self.press(pygame.K_RETURN, "\r")
        elif roll < 0.25:
            self.press(pygame.K_ESCAPE)
        elif roll < 0.3:
            self.click(1, self.mouse)

    def use_menu(self):
        import pygame

        roll = self.rng.random()
        if roll < 0.45:
            self.click(self.rng.choice((1, 1, 1, 3)), (self.rng.randint(400, 1400), self.rng.randint(100, 800)))
        elif roll < 0.55:
            pygame.event.post(pygame.event.Event(pygame.MOUSEWHEEL, y=self.rng.choice((-1, 1)), x=0))
        elif roll < 0.7:
            keys = "e", "s", "u", "up", "down", "return", "1", "tab"
            self.press(pygame.key.key_code(self.rng.choice(keys)))
        elif roll < 0.85:
            self.press(pygame.K_ESCAPE)

    def play(self, game, frame):
        import pygame

        from core.settings import move_keys

        if frame % 30 == 0:
            self.keys.down = {key for key in move_keys() if self.rng.random() < 0.4}
            if self.rng.random() < 0.3:
                self.keys.down |= {pygame.K_e, pygame.K_LSHIFT}
        roll = self.rng.random()
        if roll < 0.10:
            self.click(self.rng.choice((1, 3)), self.mouse)
        elif roll < 0.16:
            self.press(pygame.K_e)
        elif roll < 0.19:
            self.press(self.rng.choice([key for key in game.key_actions if key != pygame.K_e]))
        if frame % 350 == 0:
            self.teleport(game)
        if frame % 900 == 0:
            self.equip_up(game)
        # Mortal, but not dead every ten seconds.
        if frame % 250 == 0 and self.rng.random() < 0.6:
            game.player.hp = game.player.max_hp

    def teleport(self, game):
        import core.constants as c

        world, player = game.world, game.player
        if world.underground is not None:
            return
        spots = [(village.x + 90, village.y + 60) for village in world.villages]
        spots += [(poi.x + 60, poi.y) for poi in world.pois]
        spots += [(building.x, building.y) for building in world.buildings[:40]]
        for _ in range(6):
            spots.append((player.x + self.rng.uniform(-4000, 4000), player.y + self.rng.uniform(-4000, 4000)))
        player.x, player.y = world.safe_spot_near(*self.rng.choice(spots), c.Player.SIZE / 2)
        world.prepare(player)

    def equip_up(self, game):
        from game.entities.items import Item, item_type_from_name, roll_bonus, roll_rarity

        player = game.player
        for name in self.rng.sample(GEAR, 8):
            kind = item_type_from_name(name)
            rarity = roll_rarity(luck=2.0)
            quantity = 5 if kind in ("potion", "ammo", "bomb") else 1
            item = Item(player.x, player.y, name, kind, roll_bonus(kind, rarity), rarity, quantity=quantity)
            item.picked_up = True
            if player.add_item(item) is item:
                game.world.items.append(item)
        player.add_coins(self.rng.randint(0, 400))


def check(game):
    """What only goes wrong once somebody has been playing, on top of `smoke.check`."""
    import smoke

    problems = smoke.check(game)
    world, player = game.world, game.player
    for where, items in (("world.items", world.items), ("the bag", player.inventory)):
        count = collections.Counter(item.id for item in items)
        problems += [f"{item.name} is twice in {where}" for item in items if count[item.id] > 1]
    problems += [f"{item.name} has quantity {item.quantity}" for item in world.items if item.quantity <= 0]
    if player.coins < 0:
        problems.append("negative coins")
    for body in (*world.npcs, *world.monsters):
        if body.hp <= 0:
            problems.append(f"a dead {type(body).__name__} is still standing")
    for npc in world.npcs:
        if npc.surrendered and npc.wander.target is not None:
            problems.append("a surrendered villager is strolling")
    for quest in game.dialogue_manager.quest_system.active_quests:
        if quest.is_completed:
            problems.append(f"a completed {quest.quest_type} quest is still in the log")
        if quest.quest_type == "steal" and quest.item is None:
            home = next((b for b in world.buildings if b.id == quest.target_building_id), None)
            if home is None or home.looted:
                problems.append("a steal quest is after a chest already empty")
    return problems


def boot(seed, new_game=True):
    game, clock = harness.boot(seed=seed, frame_ms=FRAME_MS, new_game=new_game)
    time.time = lambda: EPOCH + clock.ticks / 1000
    return game, clock


def saved(game):
    """What a reload has to bring back."""
    import smoke

    return {
        "named villagers": smoke.named(game.world, leave_out=game.world.events.caravan()),
        "quests": sorted(quest.quest_type for quest in game.dialogue_manager.quest_system.active_quests),
        "bag": sorted(item.name for item in game.player.inventory),
        "coins": game.player.coins,
    }


def play_frame(game, player, frame):
    """`Game.run`'s frame with the input made up, drawing only one in three outside a talk."""
    player.act(game, frame)
    game.active_menu = game.dialogue_manager.active or any(menu.active for menu in game.menus)
    game.handle_input()
    game.quit_app = game.quit_to_menu = False
    if not game.active_menu:
        game._update_frame()
    if game.dialogue_manager.active or frame % 3 == 0:
        game._draw_frame()
    if game.player.hp <= 0:
        game._respawn()


def _no_model(_answer):
    from llm import llm_request_queue

    llm_request_queue._available = False


def play(seed, frames):
    """One seed, already inside its own copy of the tree."""
    faulthandler.dump_traceback_later(FREEZE_S, exit=True)
    # The real queue rather than the stub, told there is no model: `offline.py` answers, so
    # conversations and quests read like the ones a player gets.
    harness._stub_llm = _no_model
    time.sleep = lambda _seconds: None
    game, clock = boot(seed)
    import smoke

    player = Player(seed)
    found = {}

    def report(problem, frame):
        first, count = found.get(problem, (frame, 0))
        found[problem] = (first, count + 1)

    for frame in range(1, frames + 1):
        faulthandler.dump_traceback_later(FREEZE_S, exit=True)
        try:
            play_frame(game, player, frame)
        except Exception as error:
            calls = [call for call in traceback.extract_tb(error.__traceback__) if "/src/" in call.filename][-3:]
            where = " < ".join(f"{call.filename.split('/src/')[1]}:{call.lineno}" for call in reversed(calls))
            report(f"{type(error).__name__}: {error} at {where}", frame)
            for menu in game.menus:
                menu.active = False
        clock.tick()
        if frame == QUESTS_AT:
            smoke.hand_out_quests(game)
        if frame % CHECK_EVERY == 0:
            for problem in check(game):
                report(problem, frame)
        if frame == frames // 2:
            before, ticks = saved(game), clock.ticks
            game.save_data()
            game.world.close()
            game, clock = boot(seed, new_game=False)
            clock.ticks = ticks
            for name, value in saved(game).items():
                if value != before[name]:
                    report(f"a reload changed the {name}: {before[name]} became {value}", frame)

    print(f"seed {seed}: {frames} frames, {len(game.world.npcs)} npcs, {len(found)} problem(s)")
    for problem, (first, count) in found.items():
        print(f"  frame {first}, {count} time(s): {problem}")
    return 1 if found else 0


def run_seed(seed, frames, ref):
    with sandbox(ref) as root:
        command = [sys.executable, "scripts/verify/fuzz.py", "--child", "--seeds", str(seed), "--frames", str(frames)]
        result = subprocess.run(command, cwd=root, env=child_env(), capture_output=True, text=True)
    print(result.stdout.strip() or f"seed {seed}: crashed\n{result.stderr.strip()}", flush=True)
    return result.returncode


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    parser.add_argument("--frames", type=int, default=2400)
    parser.add_argument("--ref", help="play src as it was at this git ref")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        return play(args.seeds[0], args.frames)

    with ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        codes = list(pool.map(lambda seed: run_seed(seed, args.frames, args.ref), args.seeds))
    return 1 if any(codes) else 0


if __name__ == "__main__":
    sys.exit(main())
