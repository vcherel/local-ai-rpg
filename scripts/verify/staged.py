"""Situations a run of the world does not walk into by itself, set up by hand.

Each one is a bug that was shipped once. `smoke.py` runs them on the world it has just
reloaded, so they cost no boot of their own; run alone, nothing here does anything.
"""

import math
import time


def offer(fields):
    """A quest offer, written the way `analyze_conversation_for_quest` returns one."""
    return {"has_quest": True, "quest_description": f"test {fields['quest_type']}", "reward_item": "", **fields}


def _villager(game, taken=()):
    return next(
        npc
        for npc in game.world.npcs
        if not (npc.is_guard or npc.is_merchant or npc.is_greeter or npc.hostile or npc.asleep)
        and npc.quest is None
        and not any(npc is other for other in taken)
    )


def _beside(game, npc):
    """The player, face to face with somebody and with nothing else in reach."""
    game.player.x, game.player.y = npc.x, npc.y + 30
    game.player.orientation = 0.0
    game.world.monsters.clear()


# --- what a save has to bring back ------------------------------------------------------


def stand_up_town(game):
    """A walled town with archers on it and one of its guards lent to the tavern door, which
    is the most a settlement can have for a save to lose."""
    from game.entities.village_sites import village_site

    world = game.world
    for ring in range(1, 14):
        for cx in range(-ring, ring + 1):
            for cy in range(-ring, ring + 1):
                if max(abs(cx), abs(cy)) != ring or village_site(cx, cy) is None:
                    continue
                world._ensure_village((cx, cy))
                village = next((v for v in world.villages if v.chunk == (cx, cy)), None)
                if village is None or not any(npc.is_archer for npc in world.villagers_of(village)):
                    continue
                world._post_doorman(village)
                if any(npc.doorman_for is not None for npc in world.npcs):
                    return
    raise RuntimeError("no walled town with a tavern anywhere near")


def posts(world):
    """Every guard's own post and how they hold it, a doorman's being the gate they left.
    The caravan's is only passing through and is never saved."""
    caravan = world.events.caravan()
    return sorted(
        (
            tuple(round(v) for v in (npc.home if npc.post_home is None else npc.post_home)),
            npc.is_archer,
            npc.wander.radius,
            npc.wander.idle_min_ms,
        )
        for npc in world.npcs
        if npc.is_guard and not any(npc is member for member in caravan)
    )


# --- one bug each -----------------------------------------------------------------------


def ghost_threat(game):
    """A monster bites somebody and is taken off the map alive."""
    import core.constants as c
    from game.entities.monsters import Monster

    npc = _villager(game)
    monster = Monster(npc.x + 30, npc.y, c.MONSTER_KINDS[0])
    npc.threaten(monster)
    fight, _flee = game.world.militia_orders()
    if fight.get(id(npc)) is monster or npc.threat is not None:
        yield "a villager fights a monster that is not in the world"


def struck_archer(game):
    """A heavy blow on every archer. The ones on a tower are held in by it; the ones along
    the wall stand in the open, and are who used to be shoved away for good."""
    from game.blow import Blow

    world = game.world
    archers = [npc for npc in world.npcs if npc.is_archer]
    if all(world.blocked(npc.x, npc.y, npc.size / 2) for npc in archers):
        yield "no archer stands anywhere a blow could move them, so nothing was tested"
    for archer in archers:
        blow = Blow(knockback=60, kb_dir=(1.0, 0.0), blocked=world.blocked, by_player=False)
        world._resolve_npc_hit(archer, 1, game.player, game.dialogue_manager.quest_system, blow)
    for _ in range(30):
        world.advance_impulses(game.player, 16)
    moved = sum(math.dist((npc.x, npc.y), npc.home) > 1 for npc in archers)
    if moved:
        yield f"a blow knocks {moved} of {len(archers)} archers off their post"


def hostile_greeter(game):
    world = game.world
    npc = _villager(game)
    was = world.greeter, world.greeter_timer
    npc.is_greeter, world.greeter, world.greeter_timer = True, npc, 0.0
    _beside(game, npc)
    if not world._update_greeter(npc, game.player, 16):
        yield "a calm greeter beside the player does not hail them"
    npc.anger(60)
    if world._update_greeter(npc, game.player, 16) or npc.hailing:
        yield "a hostile greeter still hails the player"
    npc.is_greeter, npc.hostile_until = False, 0.0
    world.greeter, world.greeter_timer = was


def hostile_witness(game):
    npc = _villager(game)
    npc.hush_price, npc.hush_until = 20, time.time() + 60
    if not npc.hushing:
        yield "a calm witness does not ask for their money"
    npc.anger(60)
    if npc.hushing:
        yield "a hostile witness still takes hush money"
    npc.hush_price, npc.hostile_until = 0, 0.0


def sleeper(game):
    npc = _villager(game)
    _beside(game, npc)
    if game.world.npc_in_reach(game.player) is None:
        yield "nobody is in reach of a player standing over them"
    npc.asleep = True
    if game.world.npc_in_reach(game.player) is npc:
        yield "a sleeping villager can be talked to"
    npc.asleep = False


def caravan_quest(game):
    """Talk to the caravan's guard and walk away: nothing may be read for a quest."""
    from core import dialogue_log

    world, dialogue = game.world, game.dialogue_manager
    if not world.events.caravan():
        world.events._spawn_wandering_merchant(game.player)
    write, run = dialogue_log.write_conversation, dialogue._execute_pending_actions
    dialogue_log.write_conversation = lambda *_a: None
    asked = []
    dialogue._execute_pending_actions = lambda _log: asked.append(dialogue.pending_quest_analysis)
    for npc in (_villager(game), world.events.merchant_guard):
        dialogue.interact_with_npc(npc, game.npc_name_generator, world)
        dialogue.conversation.add_user_message("Any work?")
        dialogue.close()
    dialogue_log.write_conversation, dialogue._execute_pending_actions = write, run
    dialogue.pending_quest_analysis = False
    if asked != [True, False]:
        yield f"quest analysis for a villager then the caravan's guard: {asked}, not [True, False]"


def thief_marker(game):
    """What was stolen, handed in as another copy of the same thing."""
    from game.entities.items import Item

    quests, world = game.dialogue_manager.quest_system, game.world
    marked = {id(npc) for npc in world.npcs if npc.is_thief}
    giver = _villager(game)
    giver.assign_name(game.npc_name_generator)
    quests.create_quest_from_analysis(
        giver, offer({"quest_type": "recover_stolen", "item_name": "Silver Cup"}), game.npc_name_generator
    )
    cup = Item(0, 0, "Silver Cup", "misc")
    cup.picked_up = True
    game.player.add_item(cup)
    world.items.append(cup)
    if not any(npc.is_thief and id(npc) not in marked for npc in world.npcs):
        yield "a recover_stolen quest marked no thief"
    quests.complete_quest(giver)
    if any(npc.is_thief and id(npc) not in marked for npc in world.npcs):
        yield "the thief is still marked once the quest is done"


def kill_cap(game):
    import core.constants as c

    quests, giver = game.dialogue_manager.quest_system, _villager(game)
    giver.assign_name(game.npc_name_generator)
    quests.create_quest_from_analysis(
        giver, offer({"quest_type": "kill_mob", "monster_hint": "wolves", "kill_count": "200"}), game.npc_name_generator
    )
    if giver.quest.target_monster_kind != "Wolf":
        yield f"a quest about wolves is after a {giver.quest.target_monster_kind}"
    if giver.quest.kill_count > c.Quests.MAX_KILL_COUNT:
        yield f"a quest asks for {giver.quest.kill_count} kills"
    quests.remove_quest(giver)


def item_names(_game):
    from game.entities.items import item_type_from_name

    expected = {
        "Wooden Bowl": "misc",
        "Mineral Water": "misc",
        "Spring Water": "misc",
        "Bolt of Cloth": "misc",
        "Map of the Mines": "misc",
        "Taxes Ledger": "misc",
        "Rainbow Shell": "misc",
        "Longsword": "weapon",
        "Hunter's Bow": "weapon",
        "Iron Arrows": "ammo",
        "Land Mine": "bomb",
        "Gold Earrings": "accessory",
        "Chainmail Shirt": "armor",
        "Elixir of the Blade": "potion",
    }
    for name, kind in expected.items():
        if item_type_from_name(name) != kind:
            yield f"{name} is read as {item_type_from_name(name)}, not {kind}"


def bomb_in_shop(_game):
    from core.utils import parse_shop_inventories

    stock = parse_shop_inventories("1|Thunder Pot|bomb|common|20", 1)[0]
    if [entry["item_type"] for entry in stock] != ["bomb"]:
        yield "a shop's bomb loses its type"


def own_grenade(game):
    from game.entities.bomb import GRENADE

    player = game.player
    hp, grace, player.invuln_until = player.hp, player.invuln_until, 0.0
    game.world.explode(
        player.x + 5, player.y, player, game.dialogue_manager.quest_system, radius=20, damage=2, blast_kind=GRENADE
    )
    if "grenade" not in str(player.last_hit_by):
        yield f"the player's own grenade is reported as {player.last_hit_by!r}"
    player.hp, player.invuln_until, player.last_hit_by = hp, grace, ""


def bar_at_night(game):
    import core.constants as c

    clock = game.world.daynight
    was, clock.elapsed_ms = clock.elapsed_ms, c.DayNight.CYCLE_LENGTH_MS * 0.75
    game.player.hp = game.player.max_hp
    game._draw_frame()
    rect = game.player.health_bar_rect()
    seen = tuple(game.screen.get_at((rect.x + 20, rect.centery)))[:3]
    clock.elapsed_ms = was
    if seen != tuple(c.Colors.RED)[:3]:
        yield f"the health bar is {seen} at night, not {tuple(c.Colors.RED)}"


def arrow_underground(game):
    """From inside a tunnel, the way to anything outside it is the way out."""
    from game.entities.tunnel import Tunnel

    world, renderer = game.world, game.game_renderer
    drop, world.death_drop = world.death_drop, {"x": 100.0, "y": 100.0}
    x, y = game.player.x, game.player.y
    world.underground = tunnel = Tunnel((0, 0))
    game.player.x, game.player.y = tunnel.entrance
    game.update_camera()
    pointed = []
    renderer.draw_offscreen_indicators = lambda _camera, target, _blocked=(): pointed.append(target)
    game._draw_frame()
    del renderer.draw_offscreen_indicators
    if [tuple(target) for target in pointed] != [tuple(tunnel.entrance)]:
        yield f"underground the arrow points at {pointed}, not the way out {tunnel.entrance}"
    world.surface_return = (700.0, 800.0)
    world.mark_death_drop(*tunnel.entrance)
    world.underground = world.surface_return = None
    if world.death_pin() != (700.0, 800.0):
        yield f"from the surface, a death underground is pinned at {world.death_pin()}"
    world.death_drop = drop
    game.player.x, game.player.y = x, y
    game.update_camera()


def paused_anger(game):
    """The real loop with the pause menu up. Last, since `Game.run` closes the world."""
    npc = _villager(game)
    npc.anger(60)
    npc.hush_until = time.time() + 30
    until, hush = npc.hostile_until, npc.hush_until
    frames = iter([True] * 100)
    game.handle_input = lambda: next(frames, False)
    game.pause_menu.active = True
    game.run()
    paused = 100 * game.clock.frame_ms / 1000
    for name, moved in (("anger", npc.hostile_until - until), ("hush money", npc.hush_until - hush)):
        if not math.isclose(moved, paused, abs_tol=0.05):
            yield f"{paused}s on the pause screen moved a villager's {name} by {moved:.2f}s"


SITUATIONS = (
    ghost_threat,
    struck_archer,
    hostile_greeter,
    hostile_witness,
    sleeper,
    caravan_quest,
    thief_marker,
    kill_cap,
    item_names,
    bomb_in_shop,
    own_grenade,
    bar_at_night,
    arrow_underground,
    paused_anger,
)


def run(game):
    return [f"{situation.__name__}: {problem}" for situation in SITUATIONS for problem in situation(game)]
