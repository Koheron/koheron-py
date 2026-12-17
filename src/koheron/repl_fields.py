"""Public status-field selection for the live workspace."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from prompt_toolkit.application import get_app
from prompt_toolkit.filters import Condition, has_focus
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
from prompt_toolkit.layout import HSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.widgets import Button, Dialog, TextArea

from .controller import KoheronController, UnsupportedFeatureError
from .controller.api import CommandInfo
from .controller.firmware import FirmwareInfo
from .controller.status import StatusFormat, parse_status_format


@dataclass(frozen=True)
class StatusFields:
    format: StatusFormat
    mask: int
    choices: dict[str, tuple[int, CommandInfo]]

    @classmethod
    def read(cls, controller: KoheronController, metadata: dict[str, CommandInfo]) -> StatusFields:
        version = FirmwareInfo(None, controller.actual_model, "", controller.actual_version).major_version
        if version is None or version < 1:
            raise UnsupportedFeatureError("Live field selection requires V1 binary status.")
        fmt = parse_status_format(controller.command("fmtlist"))
        mask = int(controller.command("stmsk").strip(), 16)
        if len(fmt.fields) > 65 or not 0 <= mask < 1 << (len(fmt.fields) - 1):
            raise ValueError("Board returned an unsupported status mask or field count.")
        choices = {item.name: (1 << index, metadata[item.name])
                   for index, item in enumerate(fmt.fields[:-1])
                   if item.name in metadata and metadata[item.name].readable}
        if not choices:
            raise ValueError("This board reports no selectable public status fields.")
        return cls(fmt, mask, choices)

    @property
    def selected(self) -> set[str]:
        return {name for name, (bit, _) in self.choices.items() if self.mask & bit}

    def apply(self, controller: KoheronController, selected: set[str]) -> int:
        if not selected or not selected <= self.choices.keys():
            raise ValueError("Select at least one available field.")
        # Refresh before a write: another client may have changed the mask/schema.
        fmt = parse_status_format(controller.command("fmtlist"))
        if fmt.fields != self.format.fields:
            raise ValueError("The board's field list changed. Close and reopen the selector.")
        current = int(controller.command("stmsk").strip(), 16)
        if not 0 <= current < 1 << (len(fmt.fields) - 1):
            raise ValueError("Board returned an unsupported status mask.")
        editable = sum(bit for bit, _ in self.choices.values())
        mask = (current & ~editable) | sum(self.choices[name][0] for name in selected)
        if mask != current:
            try:
                controller.command("stmsk", f"{mask:X}")
                actual = int(controller.command("stmsk").strip(), 16)
                if actual != mask:
                    raise ValueError(f"Board reports stmsk {actual:X}; requested {mask:X}.")
            except Exception as exc:
                raise RuntimeError(f"{exc} Mask update not retried; its effect may be unknown. "
                                   "Close and reopen the selector to read the board's current mask.") from exc
            finally:
                # Even a lost write reply can mean the board changed its mask.
                controller._invalidate_delta_status()
        else:
            controller._invalidate_delta_status()
        return mask


class FieldSelector:
    """A local draft; only the Apply handler requests a board write."""

    def __init__(self, apply: Callable[[], None], cancel: Callable[[], None]) -> None:
        self.open = False
        self.busy = False
        self.model: StatusFields | None = None
        self.selected: set[str] = set()
        self.index = 0
        self.mouse_press: tuple[str, int, int] | None = None
        self.message = ""
        self.search = TextArea(height=1, multiline=False, prompt="Find: ", name="status-field-search",
                               read_only=Condition(lambda: self.busy))
        self.search.buffer.on_text_changed += lambda _: self.reset_index()
        self.bindings = KeyBindings()
        self.control = FormattedTextControl(self.rows, focusable=True, key_bindings=self.bindings)
        self.window = Window(self.control, height=lambda: Dimension(
            min=1, preferred=min(12, max(1, get_app().output.get_size().rows - 14)),
            max=max(1, get_app().output.get_size().rows - 14),
        ), right_margins=[ScrollbarMargin()], wrap_lines=False)
        ready = Condition(lambda: not self.busy and self.model is not None)

        @self.bindings.add("up")
        def up(event: Any) -> None:
            self.index = max(0, self.index - 1)

        @self.bindings.add("down")
        def down(event: Any) -> None:
            self.index = min(max(0, len(self.visible()) - 1), self.index + 1)

        @self.bindings.add("pageup")
        @self.bindings.add("pagedown")
        def page(event: Any) -> None:
            direction = -1 if event.key_sequence[-1].key == "pageup" else 1
            self.index = max(0, min(len(self.visible()) - 1, self.index + direction * 8))

        @self.bindings.add(" ", filter=ready)
        @self.bindings.add("enter", filter=ready)
        def toggle(event: Any) -> None:
            names = self.visible()
            if names:
                name = names[self.index]
                if name in self.selected:
                    self.selected.remove(name)
                else:
                    self.selected.add(name)

        dialog_keys = KeyBindings()

        @dialog_keys.add("escape")
        @dialog_keys.add("c-c")
        def dismiss(event: Any) -> None:
            cancel()

        @dialog_keys.add("c-s", filter=ready)
        def save(event: Any) -> None:
            apply()

        @dialog_keys.add("down", filter=has_focus(self.search))
        def focus_list(event: Any) -> None:
            event.app.layout.focus(self.control)

        buttons = [Button("All", width=7, handler=lambda: self.select_all(True)),
                   Button("None", width=8, handler=lambda: self.select_all(False)),
                   Button("Apply", width=9, handler=apply), Button("Cancel", width=10, handler=cancel)]
        focus_order = [self.search.control, self.control, *(button.control for button in buttons)]

        @dialog_keys.add("tab")
        @dialog_keys.add("s-tab")
        def move_focus(event: Any) -> None:
            # A newly opened dialog may not be in the renderer's visible windows yet.
            current = event.app.layout.current_control
            index = focus_order.index(current) if current in focus_order else 0
            direction = -1 if event.key_sequence[-1].key == "s-tab" else 1
            event.app.layout.focus(focus_order[(index + direction) % len(focus_order)])

        # Button-local bindings take precedence over Dialog's renderer-dependent
        # Tab handler on its inner Frame, including before the first redraw.
        for button in buttons:
            button.control.key_bindings = merge_key_bindings([
                button.control.key_bindings or KeyBindings(), dialog_keys,
            ])

        self.dialog = Dialog(
            title="Live fields · stmsk", modal=False,
            width=Dimension(preferred=90, max=100),
            body=HSplit([
                self.search, self.window,
                Window(FormattedTextControl(self.summary), height=2, wrap_lines=True),
                Window(FormattedTextControl("Space toggle · Ctrl+S apply · Esc cancel"), height=1),
            ], key_bindings=dialog_keys),
            buttons=buttons,
        )
        # Keep these bindings available when focus moves from the body to a button.
        self.dialog.container = HSplit([self.dialog.container], key_bindings=dialog_keys, modal=True)

    def reset_index(self) -> None:
        self.index = 0

    def load(self, model: StatusFields) -> None:
        self.model = model
        self.selected = model.selected
        self.search.text = ""
        self.index = 0
        self.message = ""
        self.busy = False

    def visible(self) -> list[str]:
        if self.model is None:
            return []
        query = self.search.text.strip().casefold()
        return [name for name, (_, info) in self.model.choices.items()
                if query in f"{name} {info.unit or ''} {info.description or ''}".casefold()]

    def select_all(self, enabled: bool) -> None:
        if not self.busy:
            # Operate on filtered results without losing choices outside the filter.
            if enabled:
                self.selected.update(self.visible())
            else:
                self.selected.difference_update(self.visible())

    def summary(self) -> str:
        if self.message:
            return self.message
        count = len(self.model.choices) if self.model else 0
        return (f"{len(self.selected)}/{count} selected · All/None: filtered\n"
                "Apply updates stmsk on this board.")

    def rows(self) -> FormattedText:
        names = self.visible()
        if not names or self.model is None:
            return FormattedText([("class:hint", "Loading fields…" if self.busy else "No matching fields")])
        self.index = min(self.index, len(names) - 1)
        result: list[Any] = []
        for index, name in enumerate(names):
            info = self.model.choices[name][1]
            style = "class:field-selected" if index == self.index else ""
            if index == self.index:
                result.append(("[SetCursorPosition]", ""))
            checked = name in self.selected
            def click(event: MouseEvent, field_name: str = name) -> None:
                if self.busy or event.button != MouseButton.LEFT:
                    return
                position = (field_name, event.position.x, event.position.y)
                if event.event_type == MouseEventType.MOUSE_DOWN:
                    self.mouse_press = position
                    self.index = self.visible().index(field_name)
                    get_app().layout.focus(self.control)
                elif event.event_type == MouseEventType.MOUSE_UP:
                    pressed, self.mouse_press = self.mouse_press, None
                    if pressed == position:
                        if field_name in self.selected:
                            self.selected.remove(field_name)
                        else:
                            self.selected.add(field_name)

            result.extend([(style + " class:status-accent", "[✓] " if checked else "[ ] ", click),
                           (style, f"{name:<12} {info.unit or '':<6}  {info.description or ''}", click),
                           ("", "\n")])
        return FormattedText(result)
