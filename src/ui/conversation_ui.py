from __future__ import annotations

from typing import TYPE_CHECKING

import pygame

import core.constants as c
from game.entities.item_icons import draw_shape_with_border
from ui import widgets

if TYPE_CHECKING:
    from core.utils import ConversationHistory


class ConversationUI:
    # Box layout: the name header takes the top 55px, the bottom 92px hold the input box
    # and the strip the "more below" hint sits in, and the rest is the message area: five
    # lines, so the player and whoever they are talking to stay in sight above it.
    BOX_HEIGHT = 277
    HEADER_HEIGHT = 55
    FOOTER_HEIGHT = 92
    CLOSE_SIZE = 30

    def __init__(self, screen):
        self.screen: pygame.Surface = screen

        self.scroll_offset = 0
        self.max_visible_height = self.BOX_HEIGHT - self.HEADER_HEIGHT - self.FOOTER_HEIGHT
        self.line_height = 26

        self.user_input = ""

    def handle_text_input(self, event) -> str:
        if event.key == pygame.K_RETURN:
            return self.take_input()
        elif event.key == pygame.K_BACKSPACE:
            self.user_input = self.user_input[:-1]
        elif event.unicode and event.unicode.isprintable() and len(self.user_input) < 150:
            self.user_input += event.unicode
        return None

    def take_input(self) -> str | None:
        """The line typed so far, emptying the box, or None if there is nothing in it."""
        if not self.user_input.strip():
            return None
        message, self.user_input = self.user_input, ""
        return message

    def scroll(self, direction: int, history: ConversationHistory, npc_name: str):
        """Move the view by one line. Positive direction scrolls up, towards older text."""
        scroll_amount = -self.line_height * direction
        max_scroll = self._max_scroll(history, npc_name)
        self.scroll_offset = max(0, min(self.scroll_offset + scroll_amount, max_scroll))

    def auto_scroll(self, history: ConversationHistory, npc_name: str):
        self.scroll_offset = self._max_scroll(history, npc_name)

    def reset(self):
        self.user_input = ""
        self.scroll_offset = 0

    def _max_scroll(self, history: ConversationHistory, npc_name: str) -> int:
        total_height = self._calculate_total_height(history.messages, npc_name)
        return max(0, total_height - self.max_visible_height)

    def _calculate_total_height(self, messages: list, npc_name: str) -> int:
        total_height = 0
        for msg in messages:
            prefix = "You: " if msg["role"] == "user" else f"{npc_name}: "
            lines = widgets.wrap_text(prefix + msg["content"], c.Fonts.medium, c.Screen.WIDTH - 60)
            total_height += len(lines) * self.line_height
        return total_height

    def panel_rect(self) -> pygame.Rect:
        """The box itself, for anything drawn over the top of it (the quest arrow) to keep
        off. Computed the same way `draw` places it."""
        return pygame.Rect(10, c.Screen.HEIGHT - self.BOX_HEIGHT - 25, c.Screen.WIDTH - 20, self.BOX_HEIGHT)

    def close_button_rect(self) -> pygame.Rect:
        """The cross in the box's top right corner. Computed, not stored, so it can be
        hit-tested on a frame the box hasn't drawn yet."""
        box_y = self.panel_rect().top
        return pygame.Rect(c.Screen.WIDTH - 22 - self.CLOSE_SIZE, box_y + 12, self.CLOSE_SIZE, self.CLOSE_SIZE)

    def draw_shop_button(self, coins: int) -> pygame.Rect:
        """The Shop button left of the close cross, with the player's coins beside it.
        Haggling with a merchant is the one conversation where what's in the purse decides
        what to say next."""
        close = self.close_button_rect()
        rect = pygame.Rect(0, 0, 130, 30)
        rect.topright = (close.left - 12, close.top)
        hovered = rect.collidepoint(pygame.mouse.get_pos())
        widgets.draw_button(
            self.screen,
            rect,
            "Shop",
            c.Fonts.button,
            hovered=hovered,
            text_color=(100, 255, 100),
            accent=(100, 255, 100),
        )
        amount = c.Fonts.button.render(str(coins), True, c.Colors.ACCENT)
        right = rect.left - 14
        self.screen.blit(amount, (right - amount.get_width(), rect.centery - amount.get_height() // 2))
        coin_center = (right - amount.get_width() - 16, rect.centery)
        draw_shape_with_border(self.screen, "coin", coin_center, 8, (235, 205, 80), 2)
        return rect

    def draw(self, npc_name: str, history: ConversationHistory, ended: bool = False, reaction: tuple | None = None):
        box_height = self.BOX_HEIGHT
        box_y = self.panel_rect().top

        pygame.draw.rect(self.screen, c.Colors.MENU_BACKGROUND, (10, box_y, c.Screen.WIDTH - 20, box_height))
        pygame.draw.rect(self.screen, c.Colors.WHITE, (10, box_y, c.Screen.WIDTH - 20, box_height), 2)

        name_surface = c.Fonts.title.render(npc_name, True, c.Colors.YELLOW)
        self.screen.blit(name_surface, (25, box_y + 10))
        # How the last line landed with them, beside their name for a moment.
        if reaction is not None:
            text, color = reaction
            said = c.Fonts.medium.render(text, True, color)
            self.screen.blit(
                said,
                (25 + name_surface.get_width() + 24, box_y + 10 + (name_surface.get_height() - said.get_height()) // 2),
            )

        self._draw_close_button()
        self._draw_messages(self.screen, box_y, npc_name, history.messages)

        if ended:
            self._draw_ended_notice(self.screen, box_y, box_height)
        else:
            self._draw_input_box(self.screen, box_y, box_height)

    def _draw_close_button(self):
        rect = self.close_button_rect()
        hovered = rect.collidepoint(pygame.mouse.get_pos())
        widgets.draw_button(self.screen, rect, "", c.Fonts.button, hovered=hovered)
        color = c.Colors.ACCENT if hovered else c.Colors.WHITE
        inset = 9
        pygame.draw.line(
            self.screen, color, (rect.left + inset, rect.top + inset), (rect.right - inset, rect.bottom - inset), 2
        )
        pygame.draw.line(
            self.screen, color, (rect.right - inset, rect.top + inset), (rect.left + inset, rect.bottom - inset), 2
        )

    def _draw_messages(self, screen: pygame.Surface, box_y: int, npc_name: str, messages: list):
        message_area_y = box_y + self.HEADER_HEIGHT
        clip_rect = pygame.Rect(20, message_area_y, c.Screen.WIDTH - 40, self.max_visible_height)
        screen.set_clip(clip_rect)

        y_offset = message_area_y - self.scroll_offset
        total_height = self._calculate_total_height(messages, npc_name)

        for msg in messages:
            if msg["role"] == "user":
                prefix = "You: "
                color = c.Colors.CYAN
            else:
                prefix = f"{npc_name}: "
                color = c.Colors.WHITE

            lines = widgets.wrap_text(prefix + msg["content"], c.Fonts.medium, c.Screen.WIDTH - 60)
            for line in lines:
                text_surface = c.Fonts.medium.render(line, True, color)
                screen.blit(text_surface, (25, y_offset))
                y_offset += self.line_height

        screen.set_clip(None)

        # Hints for both directions: scrolled down to the newest line, the earlier text is
        # still up there with nothing on screen saying so.
        max_scroll = max(0, total_height - self.max_visible_height)
        if self.scroll_offset > 0:
            hint = c.Fonts.text.render("^ earlier (up arrow / wheel)", True, c.Colors.YELLOW)
            # Stops short of the right edge: a merchant's Shop button sits in that corner.
            screen.blit(hint, (c.Screen.WIDTH - 200 - hint.get_width(), message_area_y - 30))
        if self.scroll_offset < max_scroll:
            hint = c.Fonts.text.render("v more (down arrow / wheel)", True, c.Colors.YELLOW)
            screen.blit(hint, (c.Screen.WIDTH - 30 - hint.get_width(), message_area_y + self.max_visible_height + 2))

    def _draw_input_box(self, screen: pygame.Surface, box_y: int, box_height: int):
        input_y = box_y + box_height - 60
        pygame.draw.rect(screen, c.Colors.BLACK, (20, input_y, c.Screen.WIDTH - 40, 35))
        pygame.draw.rect(screen, c.Colors.WHITE, (20, input_y, c.Screen.WIDTH - 40, 35), 2)

        input_text = self.user_input + "|"
        input_surface = c.Fonts.medium.render(input_text, True, c.Colors.WHITE)
        screen.blit(input_surface, (30, input_y + 1))  # + is to fix y position of input text

    def _draw_ended_notice(self, screen: pygame.Surface, box_y: int, box_height: int):
        notice_y = box_y + box_height - 60
        notice = c.Fonts.medium.render("The conversation is over. Press Escape to leave.", True, c.Colors.BORDER)
        screen.blit(notice, (30, notice_y + 1))
