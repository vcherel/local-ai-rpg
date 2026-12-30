from __future__ import annotations

import itertools
import math
import random
from typing import TYPE_CHECKING

import pygame

import core.constants as c
from core.audio import play_sound
from game.blow import Blow
from game.entities.boss import Boss
from game.entities.buildings import Building
from game.entities.critter import Critter
from game.entities.npcs import NPC
from game.entities.projectile import ARROW_COLOR, STONE_COLOR, Projectile
from game.navigation import Point

if TYPE_CHECKING:
    from game.entities.player import Player
    from llm.quest_system import QuestSystem


class WorldVillagers:
    """Every villager's frame: what one does about an intruder, a shut door, a bed at
    curfew or an empty street.

    Mixed into `World`, which owns the lists these methods read and mutate (`npcs`,
    `villages`, `buildings`, `projectiles`, `mob`). Split out of `world.py` purely for
    size, the same way the blows and the streaming were: this is one coherent job, driven
    from `_update_npcs` once a frame, and the rest of the class is world state and lookups.

    A settlement acts as a settlement rather than as a crowd of individuals, so the orders
    are worked out for everyone at once (`_mob_orders`, `militia_orders`) and
    each villager is then walked through the one they were given.
    """

    def _update_npcs(self, player: Player, dt, quest_system: QuestSystem):
        """Every villager's frame: fighting off an intruder, running for a door, hunting the
        player, or wandering their street.

        The world picks what each of them is doing and hands it to `NPC.update`, which gives
        back whatever its swing landed so the blow can be taken off the right list. A
        villager only ever fights one thing at a time, and defending the settlement comes
        first: a monster in the street is more pressing than a grudge."""
        indoors = self.building_at(player.x, player.y) is not None
        if self._greeter_pending:
            self._designate_greeter(player)
        if self.greeter is not None and self.greeter_timer > 0:
            self.greeter_timer = max(0.0, self.greeter_timer - dt / 1000.0)
        self._keep_curfew(player)
        self._restock_merchants()
        fight, flee = self.militia_orders()
        mob = self._mob_orders(player, flee, quest_system)
        # An archer is in the orders so `_loose_arrows` knows what they are shooting at, but
        # never in the crowd: a body on a tower roof is not one of the ring of people pushing
        # in around the player, and being shouldered by that ring is what walked them off it.
        crowd = [npc for npc in self.npcs if id(npc) in mob and not npc.is_archer]
        all_home = self._households_in(mob) if self.curfew_on else frozenset()
        defenders = [npc for npc in self.npcs if id(npc) in fight]
        self.assign_surround_slots(crowd, player)
        self._throw_stones(player, mob)
        self._work_gates(player, dt)
        self._loose_arrows(fight, mob, player)

        for npc in self.npcs:
            # Put out at the top of every frame and lit again by the one thing that lights
            # it: the walk home. Nothing else in the world carries a light.
            npc.lantern = False
            if npc.is_archer:
                # Posted on a tower roof, which is solid ground: never unstuck off it, never
                # walked off it, never pushed off it. All they do is aim and loose
                # (`_loose_arrows`), so the frame is run with nothing to walk to.
                npc.update(player, dt, self.blocked, face_player=False)
                continue
            engaged = id(npc) in mob or id(npc) in fight or id(npc) in flee
            if npc.asleep:
                # In bed, which is a piece of furniture and so a solid: the other body in a
                # settlement exempt from being put back on open ground, for the same reason
                # the archer on the roof is. Anything at all to do (dawn, a fight, a monster
                # in the street) has them out of it first, and the `unstick` below is what
                # puts their feet on the floor.
                if self.curfew_on and not engaged:
                    # Given the frame anyway, with their own spot as the place to go, so
                    # anger still cools overnight and nothing else moves them.
                    npc.update(player, dt, self.blocked, refuge=(npc.x, npc.y), face_player=False)
                    continue
                npc.asleep = False
            # Anything standing inside a solid is put back on open ground before it tries to
            # move: from in there every step it could take would be refused, and a villager
            # a village was built on top of stayed in the wall for the rest of the save.
            self.unstick(npc, c.Entities.NPC_SIZE / 2)
            # And anything standing on legal ground it cannot get off (the inside corner of
            # an L, the neck between two houses) is prised out of it: that one is invisible
            # to `blocked` and only shows up as a body that has meant to move for a while
            # and has not.
            # Walking home is meaning to move like any other errand. Left out of this, the
            # one rescue written for a body pinned on a corner was switched off for exactly
            # the walk that pins them there.
            going_home = id(npc) not in mob and self._turning_in(npc)
            # The greeter's walk over is one more: `hailing` is set by `_update_greeter`
            # below and read here a frame late, which is fine. Only the walk counts, since
            # the wait at the end of it is standing still on purpose.
            greeting = npc.hailing and npc.distance_to_point(player.get_pos()) > c.Onboarding.GREET_STOP_DISTANCE
            self.unwedge(
                npc,
                c.Entities.NPC_SIZE / 2,
                dt,
                wants_move=engaged or going_home or greeting or npc.wander.target is not None,
            )
            enemy = fight.get(id(npc))
            # The orders were worked out once for the whole street, so the neighbour who
            # went first may already have finished this one off.
            if enemy is not None and (enemy.hp <= 0 or not self._in_world(enemy)):
                enemy = None
            if enemy is not None:
                self._npc_fights(npc, enemy, player, dt, quest_system, defenders)
                continue

            shelter = flee.get(id(npc))
            if shelter is not None:
                self._npc_flees(npc, shelter, player, dt)
                continue

            # Night, and nothing to fight: whoever is not already after the player leaves
            # off what they were doing and goes home to bed. A settlement after dark is a
            # street of shut doors and lit windows, which is what makes coming back into one
            # at dusk worth something and makes the wilds at night worth avoiding.
            if going_home:
                home = self._home_for(npc)
                if home is not None:
                    self._npc_sleeps(npc, home, player, dt, shut=id(home) in all_home)
                    continue

            if npc.is_greeter and self._update_greeter(npc, player, dt):
                continue

            self._wake_up(npc)
            self._npc_walks(npc, player, dt, mob, crowd, indoors)

    def _update_greeter(self, npc: NPC, player: Player, dt) -> bool:
        """The starting-town villager closing the distance to offer the first quest.

        Walks over once the delay has run and stops a short way off, waiting there with
        the prompt up (`GameInteractions._offer_npc` gives it the wording). Returns True
        while it is handling the walk, False before the delay has run or once they have a
        quest to their name: the quest is granted when the player hears them out
        (`DialogueManager.close`), and that is what stands them down."""
        npc.hailing = False
        if npc.quest is not None:
            npc.is_greeter = False
            self.greeter = None
            return False
        # Turned on the player before they were heard out: the errand waits for them to
        # calm down, and until then they fight like everybody else.
        if npc.hostile or npc.surrendered:
            return False
        if self.greeter_timer > 0:
            return False
        # A wall is not something a villager paths around (`chase_waypoint` only knows
        # buildings), so the greeter closes in when the player is on the home settlement's
        # grounds, or near it and in plain sight, and otherwise wanders as normal until
        # they come into town.
        home = self.village_at(npc.x, npc.y)
        on_grounds = home is not None and home.distance_to_point(player.get_pos()) <= home.grounds_radius
        if not on_grounds:
            if npc.distance_to_point(player.get_pos()) > c.Onboarding.GREET_APPROACH_RANGE:
                return False
            if not self.line_of_sight(npc.x, npc.y, player.x, player.y):
                return False
        goal = (player.x, player.y)
        npc.hailing = True
        if npc.distance_to_point(goal) <= c.Onboarding.GREET_STOP_DISTANCE:
            # Arrived: stand where they are and face the player, waiting to be heard out.
            # Run without a walk of any kind so the wander does not drift them off the spot.
            npc.orientation = math.atan2(player.y - npc.y, player.x - npc.x) + math.pi / 2
            return True
        # Their own door and their own gate open for them: otherwise a greeter whose timer
        # ran out while they were indoors would walk to the leaf and stand against it.
        self.open_door_for(npc)
        self.pass_gate_for(npc, c.Entities.NPC_SIZE / 2, Point(*goal))
        waypoint = self.chase_waypoint(npc, player, c.Entities.NPC_SIZE / 2)
        npc.update(
            player,
            dt,
            self.blocked,
            waypoint,
            refuge=goal,
            refuge_reach=c.Onboarding.GREET_STOP_DISTANCE,
            terrain_mult=self.terrain_speed(npc.x, npc.y),
        )
        return True

    def _keep_curfew(self, player: Player):
        """The settlement's night starting and ending: the bell, the hour every villager's
        own bedtime is counted from, and who is put on the tavern door until dawn.

        The one place either edge is answered, so nothing else has to compare the clock
        against what it was last frame. The bell is why the street empties: a town going to
        bed with no warning is a town of people who stopped what they were doing at once,
        and three tolls with a walk home behind them is an evening ending."""
        now = pygame.time.get_ticks()
        if self.daynight.curfew and not self.curfew_on:
            self.curfew_on = True
            self.curfew_at_ms = now
            self.bell_left = c.Villages.BELL_TOLLS
            self.bell_next_ms = now
            for village in self.villages:
                self._post_doorman(village)
        elif not self.daynight.curfew and self.curfew_on:
            self.curfew_on = False
            self.bell_left = 0
            self._stand_down_doormen()
        if self.bell_left and now >= self.bell_next_ms:
            # Rung where it stands rather than everywhere: a bell heard out in the wilds is
            # a sound effect, and one heard from the plaza is the town telling you the hour.
            if self.village_at(player.x, player.y) is not None:
                play_sound("bell")
            self.bell_left -= 1
            self.bell_next_ms = now + c.Villages.BELL_GAP_MS

    def _turning_in(self, npc: NPC) -> bool:
        """Whether this one has left off their evening and started for home yet.

        Their own hour rather than the town's (`NPC.bedtime_delay_ms`), and later again for
        whoever lives over the tavern, so the street thins out over the minute after the
        bell instead of emptying on the frame it rings. A guard's night is their post, so
        they never have one."""
        if not self.curfew_on or npc.is_guard:
            return False
        home = self._home_for(npc)
        late = c.Villages.TAVERN_LATE_MS if home is not None and home.kind == "tavern" else 0.0
        return pygame.time.get_ticks() - self.curfew_at_ms >= npc.bedtime_delay_ms + late

    def _post_doorman(self, village) -> None:
        """Put somebody on the tavern door for the night, in a settlement that can spare one.

        Only a walled settlement has anybody to spare, which is the whole of "some villages":
        out on the border a bed is taken and risked, and in a town it is paid for at the door
        (`room_price`). The doorman is an ordinary guard given a different anchor for the
        night, so the militia orders, the mob and the surround slots go on treating them as
        what they are, and dawn puts them back on their gate."""
        if not village.defended:
            return
        tavern = next(
            (
                b
                for b in self.buildings_in_range(village.x, village.y, village.grounds_radius)
                if b.kind == "tavern" and village.contains_point(b.x, b.y)
            ),
            None,
        )
        if tavern is None:
            return
        spot = tavern.door_front()
        guards = [
            npc
            for npc in self.npcs
            if npc.is_guard and not npc.is_archer and npc.doorman_for is None and village.contains_point(npc.x, npc.y)
        ]
        guard = min(guards, key=lambda npc: npc.distance_to_point(spot), default=None)
        if guard is None:
            return
        guard.doorman_for = tavern
        guard.post_home = guard.home
        guard.home = spot
        guard.wander.interrupt()

    def _stand_down_doormen(self) -> None:
        """Dawn: everybody put on a tavern door last night goes back to their gate."""
        for npc in self.npcs:
            if npc.doorman_for is None:
                continue
            npc.doorman_for = None
            if npc.post_home is not None:
                npc.home = npc.post_home
                npc.post_home = None
            npc.wander.interrupt()

    def doorman_for(self, building) -> NPC | None:
        """Whoever is standing on this tavern's door tonight, or None.

        Asked when the player is about to take a room and nowhere else, so it walks the
        settlement's people rather than keeping an index of one body."""
        if building is None:
            return None
        return next((npc for npc in self.npcs if npc.doorman_for is building and npc.hp > 0), None)

    def room_price(self, building) -> int:
        """What a room in this tavern costs tonight, or 0 where nobody is on the door.

        Off the settlement's tier like every other price, and 0 by day and in a hamlet: the
        charge is the doorman, not the building. A room paid for is not a room stolen, so
        this is also what decides whether sleeping here is trespass (`Game._sleep_in_bed`)."""
        if self.doorman_for(building) is None:
            return 0
        village = self.village_at(building.x, building.y)
        tier = village.tier if village is not None else 0
        prices = c.Villages.ROOM_PRICE_BY_TIER
        return prices[max(0, min(tier, len(prices) - 1))]

    def _npc_fights(self, npc: NPC, enemy, player: Player, dt, quest_system: QuestSystem, defenders: list):
        """One villager's frame spent meeting whatever the settlement sent them at.

        Their own gate is worked on the way, exactly as it is on the way to the player: what
        they were sent at may be beating on the far side of it, and a guard who held the
        leaf shut between themselves and the thing they were posted against was the whole
        of why an animal could stand at a gate all night."""
        radius = c.Entities.NPC_SIZE / 2
        self.pass_gate_for(npc, radius, enemy)
        waypoint = self.chase_waypoint(npc, enemy, radius)
        damage = npc.update(
            player,
            dt,
            self.blocked,
            waypoint,
            target=enemy,
            terrain_mult=self.terrain_speed(npc.x, npc.y),
            standoff=npc.melee_standoff(enemy.size),
            crowd=defenders,
        )
        if not damage:
            return
        # An animal at the gate is nothing the player set on the town: the blow lands as
        # any unaimed one does, with nothing owed to the player for it.
        if isinstance(enemy, Critter):
            self._hurt_bystander(enemy, damage, player, quest_system)
            return
        # A militia's swing lands on whatever they were sent at, and a boss is kept on its
        # own list: handing the wrong list here would take a dying boss off nothing at all.
        self._resolve_monster_hit(
            enemy,
            self.bosses if isinstance(enemy, Boss) else self.monsters,
            damage,
            player,
            quest_system,
            Blow(kb_dir=self._dir_from(npc.x, npc.y, enemy.x, enemy.y), blocked=self.blocked, by_player=False),
        )

    def _npc_flees(self, npc: NPC, shelter, player: Player, dt):
        """One villager's frame spent running for a door and shutting it behind them, or
        simply spent running.

        `shelter` is a building when there is one to get behind and a bare point when there
        is not (`_refuge_for`): a rout in a field is still a rout, and it ends
        in open ground rather than in a doorway.

        The way round a wall is handed in as a waypoint and not as the destination: a corner
        is a step, and somebody who arrives at one stops on it."""
        door = isinstance(shelter, Building)
        goal = self._room_spot(shelter, c.Entities.NPC_SIZE / 2) if door else (shelter.x, shelter.y)
        if door:
            self.open_door_for(npc)
        self.pass_gate_for(npc, c.Entities.NPC_SIZE / 2, Point(*goal))
        waypoint = self.chase_waypoint(npc, Point(*goal), c.Entities.NPC_SIZE / 2)
        npc.update(
            player,
            dt,
            self.blocked,
            waypoint,
            refuge=goal,
            terrain_mult=self.terrain_speed(npc.x, npc.y),
        )
        if door and shelter.contains_point(npc.x, npc.y) and not shelter.door_broken:
            # Behind the door and shutting it. The player can be shut out or shut in with
            # them; either way the street is emptier than it was. Whoever is standing in the
            # frame is stepped out of it rather than sealed in it.
            self.shut_door(shelter, player)

    @staticmethod
    def _wake_up(npc: NPC):
        """Morning: somebody who went to bed behind their own shut door opens it again.

        Their wander is anchored on their doorstep, which is outside, so this is all it takes
        to put the street back: without it the first night a settlement kept was the last day
        anybody was seen in it."""
        home = npc.home_building
        if home is not None and home.door_closed and home.contains_point(npc.x, npc.y):
            home.door_open = True

    def plan_morning(self) -> None:
        """Where everybody will be standing by the time the player opens their eyes.

        The one thing a slept night owes the player: hours went by, so the street cannot be
        the exact tableau they lay down in. Everyone is got out of bed here (their door
        opened behind them, like any other dawn) and given a spot on their own patch to be
        found at, drawn the way their wander draws one: somewhere within the radius they
        already stroll, round the doorstep or the post they belong to. A guard's patch is
        their post and a merchant's is their shop, so the plan needs no ladder of roles.

        Nobody hostile is planned: a village that has turned is hunting the player and the
        night changed nothing about that. Neither is a tower archer, who is on their roof
        where they belong."""
        radius = c.Entities.NPC_SIZE / 2
        self.morning_walk = []
        for npc in self.npcs:
            if npc.is_archer or npc.hostile or npc.surrendered:
                continue
            if npc.asleep:
                # Out of bed before they are walked anywhere: the door is only opened for
                # somebody standing inside their own house, which is where they still are.
                self._wake_up(npc)
                npc.asleep = False
            spread = npc.wander.radius
            angle = random.uniform(0, 2 * math.pi)
            distance = random.uniform(spread / 3, spread)
            spot = (npc.home[0] + math.cos(angle) * distance, npc.home[1] + math.sin(angle) * distance)
            target = self.free_spot_near(spot[0], spot[1], radius, rings=3)
            self.morning_walk.append((npc, (npc.x, npc.y), target))
            npc.wander.interrupt()

    def drift_to_morning(self, progress: float) -> None:
        """Move everybody `progress` of the way to the spot `plan_morning` picked for them.

        A night is not a teleport: the fade the player watches is the walk, eased at both
        ends and facing the way it is going, so the gait animates itself off the ground
        covered like any other step. No route is worked out and no wall is slid along,
        because the screen is black across the middle of it and hours are not a stride;
        what matters is that the two ends are real. Once there, everybody is put back on
        open ground and picks a fresh stroll, and the plan is spent."""
        eased = min(1.0, max(0.0, progress))
        eased = eased * eased * (3 - 2 * eased)
        for npc, start, target in self.morning_walk:
            npc.x = start[0] + (target[0] - start[0]) * eased
            npc.y = start[1] + (target[1] - start[1]) * eased
            if target != start:
                npc.orientation = math.atan2(target[1] - start[1], target[0] - start[0]) + math.pi / 2
        if progress < 1.0:
            return
        radius = c.Entities.NPC_SIZE / 2
        for npc, _start, _target in self.morning_walk:
            self.unstick(npc, radius)
            npc.wander.interrupt()
        self.morning_walk = []

    def _households_in(self, mob: dict) -> frozenset:
        """Which homes have everybody who lives there back inside, as ids of the buildings.

        The one thing a villager going to bed cannot work out for themselves: shutting the
        door behind you while your neighbour is still on the step puts them back out into the
        street (`shut_door` clears the frame rather than sealing anyone in it), and the two
        of you do that to each other until morning. So the door is only ever shut by the last
        one in."""
        households: dict = {}
        for npc in self.npcs:
            if npc.is_guard or id(npc) in mob:
                continue
            home = self._home_for(npc)
            if home is None:
                continue
            households.setdefault(id(home), []).append((home, npc))
        return frozenset(
            key for key, people in households.items() if all(home.contains_point(one.x, one.y) for home, one in people)
        )

    def _home_for(self, npc: NPC) -> Building | None:
        """The building this one lives in: the one nearest the doorstep they were stood up
        at, which is the door they came out of.

        A merchant's home is their shop, so a night shuts the shop with them inside it
        rather than leaving them standing in the street beside it. Anyone whose house has
        been streamed out from under them has no home to walk to and simply keeps their
        street.

        Found once and kept on the villager: a building does not move once its settlement is
        laid out, and this is asked of everybody in the world on every frame of every
        night."""
        if npc.home_building is None:
            homes = [b for b in self.buildings_near(*npc.home) if b.has_door]
            # Measured to the doorstep and not to the middle of the building, because a
            # villager's home *is* a doorstep (`World._populate_npcs`): off the centres, the
            # shop across the lane won half the street.
            npc.home_building = min(homes, key=lambda b: math.dist(npc.home, b.door_front()), default=None)
        return npc.home_building

    def _npc_sleeps(self, npc: NPC, home: Building, player: Player, dt, shut: bool = True):
        """One villager's frame spent walking home for the night, getting into bed and
        staying there.

        The same walk as running from a monster (`_npc_flees`), because it is the same act:
        the door is opened, the gate is worked if their house is the other side of one, and
        it is shut behind them. What is different is only where they are going, which is
        their own bed rather than the nearest roof.

        The whole walk is routed, the last stride included. The way round the corner of the
        house is a waypoint and never the destination, or they arrive at the corner and stand
        on it until dawn, and the way across the room is routed too, so the table is walked
        round rather than into.

        The lamp in their hand is lit for the length of that walk and no longer, which is the
        whole of what a settlement's night looks like from a hill above it.

        Arriving is getting into bed (`_turn_in`), not stopping in the middle of the floor: a
        settlement after dark should be bodies in beds behind lit windows. Whoever the house
        has no bed for lies down on its floor instead (`_bed_down`), which is what somebody
        who has walked home to sleep does: standing in the room until dawn was a household
        that had come home and then decided against the night."""
        radius = c.Entities.NPC_SIZE / 2
        inside = self._room_spot(home, radius)
        door = home.door_rect()
        # The one light anybody carries, and it is carried for exactly as long as the walk
        # takes: a street at curfew is a handful of lamps converging on their own doors and
        # going out one by one, which is what the bell is announcing.
        npc.lantern = not npc.asleep and not home.contains_point(npc.x, npc.y)
        self.pass_gate_for(npc, radius, Point(*inside))
        bed = self._bed_for(npc, home)
        if home.contains_point(npc.x, npc.y):
            goal = inside
            if bed is not None:
                goal = self._bedside(home, bed, radius)
                # Arrived at the foot of it, or simply up against it: either is close enough
                # to climb in. The second half is what a room with the table pushed up to
                # the bed answers, where the foot of it is not somewhere anybody can stand.
                if npc.distance_to_point(goal) <= radius + 8 or self._rect_reach(npc, bed) <= radius + 8:
                    self._turn_in(npc, home, bed)
            elif npc.distance_to_point(goal) <= radius + 12:
                # No bed dealt to them: they lie down on the floor of the room they walked
                # home to, rather than standing in it all night.
                self._bed_down(npc)
        else:
            self.open_door_for(npc)
            # Their own door opens for them from further off than a stranger's does: they
            # live here. Left to `open_door_for` alone they walked up to a shut leaf of their
            # own and stood against it.
            if math.hypot(npc.x - door.centerx, npc.y - door.centery) <= c.Buildings.DOOR_BASH_REACH * 3:
                home.door_open = True
            goal = inside
        if not npc.asleep:
            npc.update(
                player,
                dt,
                self.blocked,
                self.chase_waypoint(npc, Point(*goal), radius),
                refuge=goal,
                refuge_reach=radius,
                terrain_mult=self.terrain_speed(npc.x, npc.y),
                face_player=False,
                pace=c.Villages.HOME_WALK_PACE,
            )
        if shut and home.contains_point(npc.x, npc.y) and not home.door_broken:
            # In for the night, and the door shut behind them, but only once everybody who
            # lives here is in (`_households_in`). Whoever is standing in the frame is
            # stepped out of it rather than sealed in it, exactly as when a village is
            # running from something.
            self.shut_door(home, player)

    def _bed_for(self, npc: NPC, home: Building):
        """The bed in this house that is this one's, or None when the household is bigger
        than the house.

        Dealt once and kept, the way the house itself is: the people who live here in a fixed
        order against the beds in a fixed order, so the same person has the same bed every
        night and two of them never climb into one. A cottage has a single bed and a tavern
        three or four; whoever the house has none for sleeps on their feet."""
        if not npc.bed_dealt:
            npc.bed_dealt = True
            # Ordered by the doorstep each of them was stood up on rather than by anything
            # about the objects: it is a coordinate the settlement's own layout decided, so
            # the same person gets the same bed in every process as well as every night.
            # Only the people who will sleep here count: a guard's post is beside somebody's
            # house and their night is spent on it, and a bed dealt to them was a resident
            # on the floor beside an empty one.
            residents = sorted(
                (one for one in self.npcs if not one.is_guard and not one.is_archer and self._home_for(one) is home),
                key=lambda one: one.home,
            )
            beds = home.interior_layout()["beds"]
            taken = [one.bed for one in residents if one is not npc and one.bed is not None]
            index = residents.index(npc)
            wanted = beds[index] if index < len(beds) else None
            if wanted is None or wanted in taken:
                # Somebody dealt earlier, off a household that has since lost a member, holds
                # that one: any bed nobody sleeps in will do.
                wanted = next((bed for bed in beds if bed not in taken), None)
            npc.bed = wanted
        if npc.bed is not None and npc.bed not in home.interior_layout()["beds"]:
            # Broken up while they were out. A pile of splinters is not a bed, and it drops
            # out of the layout the moment it comes apart (`Building.damage_prop_at`).
            npc.bed = None
        return npc.bed

    def _room_spot(self, home: Building, radius: float) -> tuple:
        """Somewhere in the middle of a room a body can actually stand and walk in to: the
        farthest point along the line from just inside the door to the room's centre that
        is still clear of the furniture. The centre itself is the obvious place to walk to
        and the wrong one in a shop, where the counter stands across it: a merchant sent
        there for the night pressed against their own counter until dawn, which from the
        street read as somebody walking into a wall."""
        room = home.interior_rect()
        nx, ny = home.outward()
        door = home.door_rect()
        depth = c.Buildings.WALL_THICKNESS + radius
        start = (door.centerx - nx * depth, door.centery - ny * depth)
        dx, dy = room.centerx - start[0], room.centery - start[1]
        steps = max(1, int(math.hypot(dx, dy) / (radius / 2)))
        spot = start
        for i in range(1, steps + 1):
            t = i / steps
            point = (start[0] + dx * t, start[1] + dy * t)
            if self.blocked(point[0], point[1], radius):
                break
            spot = point
        return spot

    def _bedside(self, home: Building, bed, radius: float) -> tuple:
        """The floor beside a bed: where somebody stands to get into it.

        A bed is furniture, so it is solid, so the walk home ends beside it rather than on
        it. The foot of it first, off the head-to-foot axis and towards the middle of the
        room, since the head of a bed is against a wall whichever way the house is turned;
        then either long side. A room is furnished before anybody is asked to walk across
        it, so the foot of a bed can have the table standing on it, and the gap left
        between the two can be legal floor a body cannot get into: a spot that is clear
        but not walkable from the middle of the room is what had a villager standing
        against their own table until dawn (`_walkable_between`). Any side that can be
        reached will do, since getting in only asks to be up against the bed."""
        room = home.interior_rect()
        middle = self._room_spot(home, radius)
        gap = radius + 4
        if bed.height >= bed.width:
            side = 1.0 if room.centery >= bed.centery else -1.0
            spots = [
                (bed.centerx, bed.centery + side * (bed.height / 2 + gap)),
                (bed.left - gap, bed.centery),
                (bed.right + gap, bed.centery),
            ]
        else:
            side = 1.0 if room.centerx >= bed.centerx else -1.0
            spots = [
                (bed.centerx + side * (bed.width / 2 + gap), bed.centery),
                (bed.centerx, bed.top - gap),
                (bed.centerx, bed.bottom + gap),
            ]
        found = None
        for spot in spots:
            found = self.free_spot_near(spot[0], spot[1], radius, rings=2)
            if self._walkable_between(found, middle, radius):
                return found
        return found

    def _walkable_between(self, start, end, radius: float) -> bool:
        """Whether a body of `radius` can walk the straight line from `start` to `end`.
        `line_of_sight` asks the same question of a point; this asks it of a body, which is
        the difference between a gap a bolt passes and one a villager does."""
        dx, dy = end[0] - start[0], end[1] - start[1]
        distance = math.hypot(dx, dy)
        steps = max(1, int(distance / (radius / 2)))
        for i in range(1, steps + 1):
            t = i / steps
            if self.blocked(start[0] + dx * t, start[1] + dy * t, radius):
                return False
        return True

    @staticmethod
    def _rect_reach(npc: NPC, rect) -> float:
        """How far a villager is from the nearest edge of a rectangle."""
        near_x = min(max(npc.x, rect.left), rect.right)
        near_y = min(max(npc.y, rect.top), rect.bottom)
        return math.hypot(npc.x - near_x, npc.y - near_y)

    @staticmethod
    def _turn_in(npc: NPC, home: Building, bed):
        """Get into bed: lie down on it, head to the wall, and stop being a body that walks.

        This is the one place in a settlement something is deliberately put on top of a solid,
        so a sleeper is exempt from `unstick` and `unwedge` for as long as they are in it
        (`_update_npcs`), exactly as a tower archer is exempt from being walked off their
        roof. Anything at all to do puts them back on their feet first."""
        npc.x, npc.y = bed.center
        npc.asleep = True
        npc.wander.interrupt()
        room = home.interior_rect()
        if bed.height >= bed.width:
            heading = -math.pi / 2 if bed.centery <= room.centery else math.pi / 2
        else:
            heading = math.pi if bed.centerx <= room.centerx else 0.0
        npc.orientation = heading + math.pi / 2

    @staticmethod
    def _bed_down(npc: NPC):
        """Lie down on the floor: what somebody the house has no bed for does with the night.

        The floor is not a solid, so unlike a sleeper in a bed this one needs nothing
        exempting them from anything. What it buys is the same thing the bed buys, which is a
        settlement after dark that is asleep rather than milling about indoors."""
        npc.asleep = True
        npc.wander.interrupt()

    def _lets_self_out(self, npc: NPC, player: Player, dt) -> bool:
        """Somebody shut inside a building whose street they belong on walks to the door
        and opens it, whatever bars it. Returns whether this frame was spent doing so.

        A wander picks its spots round the doorstep outside, so a villager whose door was
        shut behind them (the bell, a fright they ran indoors from, the player closing it)
        would pick one after another and grind against the wall between. A door is
        theirs from the inside whatever the hour or the roll says of it from the street:
        the beam is lifted, not broken, exactly as `open_door_for` lifts it for a chase."""
        room = self.building_at(npc.x, npc.y)
        if room is None or not room.door_closed or room.contains_point(*npc.home):
            return False
        radius = c.Entities.NPC_SIZE / 2
        self.open_door_for(npc)
        out = room.door_front()
        npc.update(
            player,
            dt,
            self.blocked,
            self.chase_waypoint(npc, Point(*out), radius),
            refuge=out,
            refuge_reach=radius,
            face_player=False,
            terrain_mult=self.terrain_speed(npc.x, npc.y),
        )
        return True

    def _npc_walks(self, npc: NPC, player: Player, dt, mob: dict, crowd: list, indoors: bool):
        """One villager's frame spent hunting the player, or spent on their own street."""
        # Only an angry villager actually closing on the player needs a route round the
        # houses; everyone else is wandering and steers for itself.
        chasing = id(npc) in mob
        radius = c.Entities.NPC_SIZE / 2
        if not chasing and self._lets_self_out(npc, player, dt):
            return
        if chasing:
            self.open_door_for(npc)
            self.pass_gate_for(npc, radius, player)
        waypoint = self.chase_waypoint(npc, player, radius) if chasing else None
        # A doorway is a gap one body wide, so somebody walking through one is neither
        # holding a standoff nor part of a ring: the stone-throwers' distance is what had a
        # mob hovering on the doorstep of the house the player had gone into, and the ring's
        # own shoulders are what pushed whoever did commit to the gap back into the jamb.
        # Both are lifted for exactly as long as the doorway is what they are walking through
        # (`door_commit`), which is the same commit the route itself is held by.
        through_door = chasing and npc.door_commit is not None
        standoff = 0.0 if through_door or (chasing and indoors) else mob.get(id(npc), 0.0)
        # A villager turns to greet the player in the street, but not through the wall of a
        # house they are standing in: a vision cone that always points at the player is not a
        # cone, and the whole of stealing is choosing a moment nobody is looking. Nor once
        # the bell has rung: whoever is still out is finishing their evening before their
        # own hour comes, and a street of people stopped dead and staring until each of them
        # turned for home was what that wait looked like.
        damage = npc.update(
            player,
            dt,
            self.blocked,
            waypoint,
            target=player if chasing else None,
            face_player=not indoors and not (self.curfew_on and not npc.is_guard),
            terrain_mult=self.terrain_speed(npc.x, npc.y),
            standoff=standoff,
            crowd=None if through_door else (crowd if chasing else None),
        )
        if damage:
            player.receive_damage(damage, source=npc)

    def _mob_orders(self, player: Player, flee: dict, quest_system: QuestSystem) -> dict:
        """Who in an angry village is actually coming for the player, and how close they mean
        to get: a dict of `id(npc)` to the standoff they hold.

        The same split that decides who meets a monster in the street decides this. Whoever
        `NPC.is_militia` names closes to arm's length and swings; the rest hang back at
        `Villages.MOB_STANDOFF` and throw stones, which is what makes a mob dangerous to walk
        into rather than something to be cut down one farmer at a time. Anyone already badly
        hurt (`NPC.routed`) drops out of the fight and is sent to a door instead, so a mob
        breaks rather than dying to the last of them."""
        orders: dict = {}
        for npc in self.npcs:
            if not npc.hostile:
                continue
            distance = npc.distance_to_point((player.x, player.y))
            # A village is angry everywhere, but only the people the player is standing
            # among fight them: someone whose street this is not carries on with their day
            # rather than walking the length of the settlement to join a fight they cannot
            # see. Whoever is already in it keeps it out to the longer leash, so a fight the
            # player walks away from is broken off rather than dropped the moment they cross
            # a line. An archer is the exception and answers at the range of their bow: they
            # are posted on the wall precisely to shoot what is too far off to reach.
            if npc.is_archer:
                limit = c.Villages.ARCHER_RANGE
            else:
                limit = c.Entities.NPC_HOSTILE_RANGE if id(npc) in self._engaged else c.Villages.MOB_ENGAGE_RANGE
            if distance > limit:
                continue
            if npc.routed:
                if npc.is_militia:
                    for recruit in self.call_for_help(npc):
                        # Nobody hands in a task to someone they have just joined a fight
                        # against, the same rule a provoked village goes by.
                        quest_system.remove_quest(recruit)
                elif not npc.yielded:
                    self.yield_to_player(npc)
                    continue
                shelter = self._refuge_for(npc)
                if shelter is not None:
                    flee[id(npc)] = shelter
                    continue
            if npc.is_archer:
                # An archer holds the wall and shoots off it (`_loose_arrows`); walking out
                # to swing a bow at the player is exactly what they are posted not to do.
                orders[id(npc)] = c.Villages.ARCHER_RANGE * 0.7
            elif npc.is_militia:
                # Their own weapon's length, so the one with the pitchfork fights at the
                # length of a pitchfork instead of walking up the player's nose with it.
                orders[id(npc)] = npc.melee_standoff(c.Player.SIZE)
            else:
                orders[id(npc)] = c.Villages.MOB_STANDOFF
        self._engaged = set(orders)
        return orders

    def _work_gates(self, player: Player, dt):
        """Bar the gates of any settlement that has turned on the player, lean them shut for
        the night, open them again once it is calm and light, and carry every leaf a frame
        along its swing.

        Shutting for the night is not barring: no beam goes across, so anyone on either side
        works one open with a press and walks through (`Village.push_open`). Barring is the
        wall, and only a grudge or a real mob puts it up.

        A gate is the one part of a wall that is ever a wall to the player: while it is
        barred, getting out of a town you have set against you means heaving the beam up
        yourself (`Game._lift_gate`, slow) or hacking your way through it, and a pack that
        followed you in is shut in with you. A gate already beaten down never shuts again.

        One angry villager is not a siege. A settlement only shuts itself once somebody was
        killed here (the grudge nothing runs out) or `Villages.BAR_GATES_MOB` of its people
        are after the player at once, so a caught thief costs the player a fight and not the
        way out of town."""
        for village in self.villages:
            angry = [npc for npc in self.villagers_of(village) if npc.hostile]
            # The houses first, since every settlement has doors and only some have gates.
            self._bar_doors(village, bool(angry), player)
            if not village.defended:
                continue
            village.barred = any(npc.grudge for npc in angry) or len(angry) >= c.Villages.BAR_GATES_MOB
            village.shut_for_night = c.Villages.NIGHT_GATES and self.daynight.curfew
            village.advance_gates(dt, (player.x, player.y))
            if village.barred or village.shut_for_night:
                # Whichever of the two shut it, nothing is ever sealed inside a leaf.
                self.clear_gateways(village, player)

    def _bar_doors(self, village, angry: bool, player: Player):
        """Whether this settlement's houses have their beams across right now.

        Two things put them there: the hour and the temper. A village that has gone to bed
        shuts up as well as shutting its gates, save for the tavern, which is the one door
        left open after dark; a village that has turned on the player is not a row of rooms
        to walk into while its people are outside looking for them, tavern included. Either way
        the door says so on the leaf (`BuildingArt._draw_lock`) rather than only in the
        prompt, and the window beside it is still the way in.

        Set rather than rolled, so it is one flag a building reads and nothing has to ask the
        clock or count the angry from inside a draw call.

        The leaf is shut on the frame the beam goes across and never again, which is the
        difference between a settlement shutting up and a settlement holding every door shut
        against its own people: after that frame a door somebody opened is open, and an open
        door is not a barred one (`Building.locked`). Whoever is standing in the frame is
        stepped out of it rather than sealed in it, as everywhere else."""
        for building in self.buildings_in_range(village.x, village.y, village.grounds_radius):
            if not village.contains_point(building.x, building.y):
                continue
            # The tavern is the exception to the hour and not to the temper: a town that has
            # gone to bed is still a town with one lit door in it, which is what a tavern is
            # for and where the player sleeps when every house is shut. A town that has
            # turned on the player shuts that one too.
            barred = angry or (self.curfew_on and building.kind != "tavern")
            if barred and not building.barred_now and building.door_open and not building.door_broken:
                self.shut_door(building, player)
            building.barred_now = barred

    def _loose_arrows(self, fight: dict, mob: dict, player: Player):
        """The archers posted in the towers, shooting over their own wall.

        They never come down: an archer holds their post and answers whatever the settlement
        is fighting, the monster in the street first and the player second. Their arrow is an
        ordinary `Projectile`, so it hits whatever is standing in the way, and it credits
        nobody (`by_player=False`): a town's kill is the town's."""
        now = pygame.time.get_ticks()
        for npc in self.npcs:
            if not npc.is_archer or now < npc.next_arrow_ms:
                continue
            target = fight.get(id(npc))
            if target is not None and target.hp <= 0:
                target = None
            if target is None and id(npc) in mob:
                target = player
            if target is None:
                continue
            dx, dy = target.x - npc.x, target.y - npc.y
            # Deliberately shorter than the arrow's own flight: a shot loosed at the very
            # limit of its range dies in the air as soon as its target takes a step away.
            if math.hypot(dx, dy) > c.Villages.ARCHER_RANGE * c.Villages.ARCHER_FIRE_FRAC:
                continue
            if not self.line_of_sight(npc.x, npc.y, target.x, target.y, over_walls=True):
                continue
            if not self._lane_clear(npc, target):
                continue
            npc.next_arrow_ms = now + random.randint(*c.Villages.ARCHER_COOLDOWN_MS)
            npc.start_attack_anim()
            play_sound("shoot")
            arrow = Projectile(
                npc.x,
                npc.y,
                npc.aim_at(target.x, target.y),
                c.Villages.ARCHER_DAMAGE,
                color=ARROW_COLOR,
                shake=c.Combat.PLAYER_HURT_SHAKE / 2,
                hostile=target is player,
                owner_id=id(npc),
                source_name=npc.name or "a town archer",
                max_range=c.Villages.ARCHER_RANGE,
                by_player=False,
                over_walls=True,
            )
            arrow.from_npc = True
            self.projectiles.append(arrow)

    def _throw_stones(self, player: Player, mob: dict):
        """The back of the mob doing what a crowd with no swords does: throwing things.

        Only the ones holding their distance throw, only at what they can see, and only on
        their own slow cooldown. One stone is nothing; ten people throwing them is why an
        angry village is somewhere to leave rather than somewhere to fight."""
        now = pygame.time.get_ticks()
        for npc in self.npcs:
            if mob.get(id(npc), 0.0) < c.Villages.MOB_STANDOFF or now < npc.next_stone_ms:
                continue
            dx, dy = player.x - npc.x, player.y - npc.y
            if math.hypot(dx, dy) > c.Villages.MOB_STONE_RANGE:
                continue
            if not self.line_of_sight(npc.x, npc.y, player.x, player.y):
                continue
            if not self._lane_clear(npc, player):
                continue
            npc.next_stone_ms = now + random.randint(*c.Villages.MOB_STONE_COOLDOWN_MS)
            npc.start_attack_anim()
            play_sound("shoot")
            stone = Projectile(
                npc.x,
                npc.y,
                npc.aim_at(player.x, player.y),
                c.Villages.MOB_STONE_DAMAGE,
                style="stone",
                color=STONE_COLOR,
                shake=c.Combat.PLAYER_HURT_SHAKE / 2,
                hostile=True,
                owner_id=id(npc),
                source_name=npc.name or "a villager",
                max_range=c.Villages.MOB_STONE_RANGE,
            )
            stone.from_npc = True
            self.projectiles.append(stone)

    def _lane_clear(self, shooter: NPC, target) -> bool:
        """Whether a villager has a clear lane to what they are shooting at, meaning none of
        their own people standing in it.

        Their shot cannot wound a neighbour any more (`Projectile.from_npc`), but loosing
        one straight through the back of somebody's head still looks like a mistake, and a
        crowded street should thin the volley coming out of the towers rather than leaving
        it untouched. Perpendicular distance to the segment, and only what lies between the
        two of them counts: someone standing behind the shooter is not in the way."""
        dx, dy = target.x - shooter.x, target.y - shooter.y
        span = math.hypot(dx, dy)
        if span == 0:
            return True
        for other in self.npcs:
            if other is shooter or other is target:
                continue
            along = ((other.x - shooter.x) * dx + (other.y - shooter.y) * dy) / span
            if not 0 < along < span:
                continue
            across = abs((other.x - shooter.x) * dy - (other.y - shooter.y) * dx) / span
            if across < c.Villages.FRIENDLY_LANE_WIDTH:
                return False
        return True

    def militia_orders(self) -> tuple[dict, dict]:
        """What each villager is doing about the monsters inside their settlement: who is
        going to meet one, and who is running for a door.

        Two dicts keyed by `id(npc)`: the monster to fight, and the building to hide in. A
        settlement is not a crowd of identical people, so the roll is per villager and made
        once from their home (`NPC.is_militia`): the same house always sends the same person
        out, and the rest bolt. Worked out once a frame for the whole world rather than per
        NPC, since the intruders are the short list and the villagers are the long one."""
        fight: dict = {}
        flee: dict = {}
        # A boss on the grounds is an intruder like any other, and the one that counts most:
        # a settlement that went about its day around a thing twice the size of its gate
        # read as the world forgetting to look. It carries its own, wider radii, because a
        # boss is a reason to run from further off than a wolf is.
        # Anything still in a disguise is not on this list either: a village that turned out
        # its militia on a husk nobody has seen through would be doing the player's looking
        # for them, and would put the thing down before they ever met one.
        arrived = [m for m in self.monsters if m.revealed] + [boss for boss in self.bosses if boss.rising <= 0]
        intruders = [m for m in arrived if self.village_at(m.x, m.y, c.Villages.DEFEND_MARGIN) is not None]
        # Whatever is beating on a gate is at the wall rather than inside it, and it is
        # answered all the same: the guard is posted on that gate to meet exactly this, and
        # a wolf clawing at the leaf while the watch stood a stride away inside it was a
        # watch that was not one. The mark outlives the last blow by a moment, so the
        # answer does not lapse between one swing and the next.
        now = pygame.time.get_ticks()
        assailants = [
            body
            for body in itertools.chain(self.monsters, self.critters)
            if body.gate_bash_ms >= 0 and now - body.gate_bash_ms <= c.Villages.GATE_ALARM_MS
        ]
        intruders += [body for body in assailants if body not in intruders]
        # Somebody being bitten is its own fight, so the loop is still walked with nothing on
        # anyone's grounds: what is chewing on a farmer out in a field is nobody's intruder.
        if not intruders and not any(npc.threatened_by is not None for npc in self.npcs):
            return fight, flee

        for npc in self.npcs:
            if npc.hostile:
                # Already coming for the player: the monster is the least of their problems.
                continue
            # Anybody something has actually bitten fights back, militia roll or not and
            # wherever they are standing: the roll decides who walks towards a fight, not
            # who defends themselves in one. They break like anyone else once they are cut
            # down far enough (`NPC.routed`), so a farmer swings, loses and runs for a door
            # rather than dying on the spot or never lifting a hand.
            threat = npc.threat
            if threat is not None and not self._in_world(threat):
                # Taken off the map alive (a respawn clearing the ground, a chunk unloading)
                # rather than killed, so nothing on the body itself says it is gone.
                npc.threatened_by = threat = None
            if threat is not None:
                if not npc.routed:
                    fight[id(npc)] = threat
                    continue
                refuge = self._refuge_for(npc, threat)
                if refuge is not None:
                    flee[id(npc)] = refuge
                    continue
            if not intruders:
                continue
            nearest = min(intruders, key=lambda m: npc.distance_to_point((m.x, m.y)))
            distance = npc.distance_to_point((nearest.x, nearest.y))
            boss = isinstance(nearest, Boss)
            if npc.is_militia and not npc.routed:
                if distance <= (c.Villages.BOSS_DEFEND_RADIUS if boss else c.Villages.DEFEND_RADIUS):
                    fight[id(npc)] = nearest
            elif distance <= (c.Villages.BOSS_PANIC_RADIUS if boss else c.Villages.PANIC_RADIUS):
                refuge = self._refuge_for(npc, nearest)
                if refuge is not None:
                    flee[id(npc)] = refuge
        return fight, flee

    def _in_world(self, body) -> bool:
        """Whether a monster, a boss or an animal is still on the list it belongs to."""
        return any(body is other for other in itertools.chain(self.monsters, self.bosses, self.critters))

    def _refuge_for(self, npc: NPC, threat=None) -> Building | Point | None:
        """Where this one breaks for: the nearest building they can get behind a door of, or
        open ground away from `threat` when there is no door within reach.

        Any door will do; a frightened person takes the nearest one, not their own. The
        second answer is what a rout in a field is: giving back nothing with no shelter would
        drop the caller straight through to the ordinary orders, so a farmer cut to nothing
        out in the open would turn round and fight on at full aggression.
        A rout has to end in something, and running is the something."""
        shelters = [b for b in self.buildings_near(npc.x, npc.y) if b.has_door and not b.door_broken]
        nearest = min(shelters, key=lambda b: npc.distance_to_point((b.x, b.y)), default=None)
        if nearest is not None or threat is None:
            return nearest
        angle = math.atan2(npc.y - threat.y, npc.x - threat.x)
        return Point(npc.x + math.cos(angle) * c.Villages.ROUT_RUN, npc.y + math.sin(angle) * c.Villages.ROUT_RUN)
