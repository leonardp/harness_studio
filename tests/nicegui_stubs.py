"""Centralized NiceGUI stubs for headless unit testing (with slot-stack deletion tracking)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sys
import tempfile
import types
from unittest import mock

_SLOT_STACK: list[DummyElem] = []


class DummyElem:
    def __init__(self, value=None, options=None, text: str = "", on_click=None, kind: str = "") -> None:
        self._kind = kind
        self.value = value
        self.options = options if options is not None else []
        self.text = text
        self.content = ""
        self.visible = True
        self.selected: list = []
        self.rows: list = []
        self._change_cbs: list = []
        self._events: dict = {}
        self._on_click = on_click
        self._children: list[DummyElem] = []
        self.deleted = False
        self.open_count = 0
        self.is_open = False
        if _SLOT_STACK:
            _SLOT_STACK[-1]._children.append(self)

    def _check_not_deleted(self) -> None:
        if self.deleted:
            raise RuntimeError("An element has been deleted but is still being used.")

    def _mark_deleted(self) -> None:
        self.deleted = True
        for child in self._children:
            child._mark_deleted()
        self._children.clear()

    def click(self) -> None:
        """Simulate NiceGUI click dispatch inside this button's own slot context."""
        self._check_not_deleted()
        if self._on_click is None:
            return
        with self:
            self._on_click()

    def classes(self, *_a, **_kw):
        return self

    def props(self, *_a, **_kw):
        return self

    def style(self, *_a, **_kw):
        return self

    def tooltip(self, *_a, **_kw):
        return self

    def on(self, event_name=None, handler=None, *_a, **_kw):
        if event_name is not None and callable(handler):
            self._events[str(event_name)] = handler
        return self

    def emit(self, event_name: str, event=None) -> None:
        """Dispatch a previously registered NiceGUI/Quasar event callback."""
        self._check_not_deleted()
        cb = self._events.get(str(event_name))
        if cb is not None:
            if event is None:
                cb()
            else:
                cb(event)

    def add_slot(self, *_a, **_kw):
        return self

    def update(self) -> None:
        self._check_not_deleted()

    def clear(self) -> None:
        self._check_not_deleted()
        for child in self._children:
            child._mark_deleted()
        self._children.clear()

    def open(self) -> None:
        self._check_not_deleted()
        self.open_count += 1
        self.is_open = True

    def close(self) -> None:
        self._check_not_deleted()
        self.is_open = False

    def set_visibility(self, val: bool = True, *_a, **_kw) -> None:
        self.visible = bool(val)

    def on_value_change(self, cb) -> None:
        self._change_cbs.append(cb)

    def __enter__(self):
        _SLOT_STACK.append(self)
        return self

    def __exit__(self, *_exc):
        if _SLOT_STACK and _SLOT_STACK[-1] is self:
            _SLOT_STACK.pop()
        return False


def walk_elems(root: DummyElem) -> list[DummyElem]:
    """Return root and all descendant DummyElem nodes in pre-order."""
    out = [root]
    for ch in root._children:
        out.extend(walk_elems(ch))
    return out


def find_button(root: DummyElem, label: str) -> DummyElem | None:
    """Find the first clickable button with matching label text inside a DummyElem subtree."""
    for el in walk_elems(root):
        if el.text == label and el._on_click is not None:
            return el
    return None


def collect_texts(root: DummyElem) -> list[str]:
    """Collect all non-empty text labels inside a DummyElem subtree."""
    return [str(el.text) for el in walk_elems(root) if el.text]




class ReactiveSelect(DummyElem):
    """ChoiceElement-compatible stub that fires on_value_change on value mutation."""

    def __init__(self, options=None, value=None, *, validate_on_update: bool = False, **_kw) -> None:
        self._val = value
        self._validate_on_update = validate_on_update
        self._values = list(options.keys()) if isinstance(options, dict) else list(options or [])
        super().__init__(value=value, options=options if options is not None else [])
        for k, v in _kw.items():
            setattr(self, k, v)

    @property
    def value(self):
        return self._val

    @value.setter
    def value(self, new_val) -> None:
        if self._val == new_val:
            return
        self._val = new_val
        if self._validate_on_update:
            self.update()
        evt = types.SimpleNamespace(value=new_val)
        for cb in list(self._change_cbs):
            cb(evt)

    def _update_options(self) -> None:
        self._values = list(self.options.keys()) if isinstance(self.options, dict) else list(self.options)
        if not getattr(self, "multiple", False) and self._val is not None and self._val not in self._values:
            self.value = None

    def update(self) -> None:
        self._check_not_deleted()
        if self._validate_on_update:
            self._update_options()

    def set_options(self, options, *, value=None) -> None:
        self.options = options
        self._values = list(options.keys()) if isinstance(options, dict) else list(options)
        if value is not None:
            self.value = value
        elif self._validate_on_update:
            self.update()


def install_nicegui_stubs() -> None:
    if "nicegui" not in sys.modules:
        ng_mod = types.ModuleType("nicegui")
        ng_app = mock.MagicMock()
        ng_app.storage = types.SimpleNamespace(user={})

        def _make_elem(default_val=None, text="", kind=""):
            return DummyElem(value=default_val, text=text, kind=kind)

        def _select(options=None, value=None, **_kw):
            el = DummyElem(value=value, options=options if options is not None else [], kind="select")
            for k, v in _kw.items():
                setattr(el, k, v)
            return el

        def _input(*args, value="", _kind="input", **_kw):
            el = DummyElem(value=value, kind=_kind)
            if args and isinstance(args[0], str):
                el.label = args[0]
            for k, v in _kw.items():
                setattr(el, k, v)
            return el

        def _number(*args, value=None, **_kw):
            return _input(*args, value=value, _kind="number", **_kw)

        def _button(*args, on_click=None, **_kw):
            el = DummyElem(text=str(args[0]) if args else "", on_click=on_click, kind="button")
            for k, v in _kw.items():
                setattr(el, k, v)
            return el

        def _table(columns=None, rows=None, **_kw):
            el = DummyElem(kind="table")
            el.columns = columns or []
            el.rows = rows or []
            el.selected = []
            return el

        def _upload(*_a, **_kw):
            el = DummyElem(kind="upload")
            for k, v in _kw.items():
                setattr(el, k, v)
            return el

        ui_ns = types.SimpleNamespace(
            page=lambda _path: (lambda fn: fn),
            header=mock.MagicMock(side_effect=lambda *_a, **_kw: _make_elem()),
            column=mock.MagicMock(side_effect=lambda *_a, **_kw: _make_elem()),
            row=mock.MagicMock(side_effect=lambda *_a, **_kw: _make_elem()),
            card=mock.MagicMock(side_effect=lambda *_a, **_kw: _make_elem()),
            tabs=mock.MagicMock(side_effect=lambda *_a, **_kw: _make_elem()),
            tab=mock.MagicMock(side_effect=lambda label="", **_kw: _make_elem(text=str(label), kind="tab")),
            tab_panels=mock.MagicMock(side_effect=lambda *_a, **_kw: _make_elem()),
            tab_panel=mock.MagicMock(side_effect=lambda *_a, **_kw: _make_elem()),
            separator=lambda *_a, **_kw: _make_elem(),
            select=mock.MagicMock(side_effect=_select),
            input=mock.MagicMock(side_effect=_input),
            textarea=mock.MagicMock(side_effect=lambda *a, **kw: _input(*a, _kind="textarea", **kw)),
            upload=_upload,
            number=mock.MagicMock(side_effect=_number),
            button=_button,
            label=lambda text="", **_kw: _make_elem(text=str(text), kind="label"),
            badge=lambda text="", **_kw: _make_elem(text=str(text), kind="badge"),
            icon=mock.MagicMock(side_effect=lambda *_a, **_kw: _make_elem()),
            table=_table,
            checkbox=lambda *a, value=False, **_kw: _make_elem(value, text=str(a[0]) if a else "", kind="checkbox"),
            switch=lambda *a, value=False, **_kw: _make_elem(value, text=str(a[0]) if a else "", kind="switch"),
            expansion=lambda *_a, value=False, **_kw: _make_elem(value),
            html=lambda *_a, **_kw: _make_elem(),
            markdown=lambda *_a, **_kw: _make_elem(),
            image=lambda *_a, **_kw: _make_elem(),
            dialog=lambda *_a, **_kw: _make_elem(kind="dialog"),
            log=lambda *_a, **_kw: _make_elem(),
            timer=lambda *_a, **_kw: _make_elem(),
            notify=lambda *_a, **_kw: None,
            download=lambda *_a, **_kw: None,
            run_javascript=lambda *_a, **_kw: None,
            run=lambda *_a, **_kw: None,
        )
        ng_mod.app = ng_app
        ng_mod.ui = ui_ns
        sys.modules["nicegui"] = ng_mod


def fire_change(el: DummyElem, value) -> None:
    """Set element value and invoke all registered NiceGUI on_value_change callbacks."""
    el.value = value
    evt = types.SimpleNamespace(value=value)
    for cb in list(el._change_cbs):
        cb(evt)


@contextmanager
def open_studio(
    db_path: Path | None = None,
    *,
    bootstrap: bool = False,
    role: str | None = None,
    reactive_select: bool = False,
    validate_select: bool = False,
):
    """Launch headless main_page() against a temp or caller DB, yielding (ctrl, db_path, boot_res)."""
    install_nicegui_stubs()
    import app as app_mod

    tmp_ctx = tempfile.TemporaryDirectory() if db_path is None else None
    try:
        db = Path(tmp_ctx.name) / "studio.db" if tmp_ctx is not None else Path(db_path)
        boot_res = None
        if bootstrap:
            from bootstrap import bootstrap_all

            boot_res = bootstrap_all(db)
        ui_mod = sys.modules["nicegui"].ui
        orig_select = ui_mod.select
        if reactive_select or validate_select:
            ui_mod.select = lambda options=None, value=None, **_kw: ReactiveSelect(
                options=options, value=value, validate_on_update=validate_select, **_kw
            )
        try:
            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db):
                with DummyElem(kind="page") as page_root:
                    if role is not None:
                        with mock.patch.object(app_mod, "get_app_role", return_value=role):
                            ctrl = app_mod.main_page()
                    else:
                        ctrl = app_mod.main_page()
                ctrl._page_root = page_root
                yield ctrl, db, boot_res
        finally:
            if reactive_select or validate_select:
                ui_mod.select = orig_select
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
