"""The selected session: what it is, where it came from, and what state its workspace is in."""
from __future__ import annotations

from datetime import datetime
from html import escape

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QStackedWidget, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from .. import context_note
from ..antigravity import open_desktop
from ..models import Provider, Session, SyncState
from ..service import ContextBridge, open_in_terminal, resume_text
from .theme import colors, provider_color, severity_color
from .workers import run_task


def _short_path(path: str, limit: int = 58) -> str:
    """A long unbroken path can't wrap in a label; the tooltip keeps the full one."""
    return path if len(path) <= limit else f"{path[:20]}…{path[-(limit - 21):]}"


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def fmt_time(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M") if ms else "unknown"


def label(text: str = "", role: str | None = None, wrap: bool = False, select: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    if select:
        widget.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return widget


def scroll(body: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidget(body)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    return area


def pill_html(text: str, color: str) -> str:
    return f'<span style="color:{color}; font-weight:600;">{escape(text)}</span>'


class FactGrid(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(7)
        self.grid.setColumnStretch(1, 1)

    def fill(self, rows: list[tuple[str, str]]) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for i, (name, value) in enumerate(rows):
            key = label(name, "muted")
            key.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            self.grid.addWidget(key, i, 0)
            self.grid.addWidget(label(value, wrap=True, select=True), i, 1)


class LineageView(QWidget):
    """The session's logical conversation as a chain of transfers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 8, 0, 8)
        self.box.setSpacing(6)

    def fill(self, current: Session, chain: list[dict], copies: list[dict]) -> None:
        while self.box.count():
            item = self.box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not chain and not copies:
            self.box.addWidget(label(
                "No recorded relationship to another session. A title or folder match is not "
                "treated as one.", "muted", wrap=True))
            self.box.addStretch(1)
            return
        for copy in copies:
            src = Provider(copy["src_provider"]).label
            dst = Provider(copy["dst_provider"]).label
            when = copy["started_at"][:16].replace("T", " ")
            self.box.addWidget(label(f"{src} → {dst}   ·   {when}", wrap=True))
            self.box.addWidget(label("Separate copy. Later edits stay in their own conversation.",
                                     "muted", wrap=True))
        for entry in chain:
            link = entry["link"]
            card = QFrame()
            card.setProperty("role", "card")
            inner = QVBoxLayout(card)
            inner.setContentsMargins(10, 8, 10, 8)
            inner.setSpacing(3)
            head = QLabel(f"{self._node(link.src_provider, link.src_id, entry['src'], current)}"
                          f"  →  {self._node(link.dst_provider, link.dst_id, entry['dst'], current)}")
            head.setTextFormat(Qt.RichText)
            head.setWordWrap(True)
            inner.addWidget(head)
            when = (link.transferred_at or "")[:16].replace("T", " ")
            how = {"import": "Imported", "native_import": "Codex importer", "round-trip": "Synced back",
                   "delta_import": "Handoff (new work only)", "continuation": "Separate continuation"
                   }.get(link.relation, link.relation)
            origin = {"contextbridge": "ContextBridge", "claude-ledger": "Claude import ledger",
                      "codex-ledger": "Codex import ledger", "transcript-marker": "transcript provenance"
                      }.get(link.origin, link.origin)
            inner.addWidget(label(f"{how} · {when} · recorded by {origin}", "faint", wrap=True))
            if link.bounded:
                inner.addWidget(label("Context-bounded: the destination holds a partial history.", "faint"))
            self.box.addWidget(card)
        self.box.addStretch(1)

    def _node(self, provider: Provider, sid: str, session: Session | None, current: Session) -> str:
        color = provider_color(provider.value)
        name = f"{provider.label} {sid[:13] if provider is Provider.CODEX else sid[:8]}"
        text = pill_html(name, color)
        if session is None:
            text += ' <span style="color:%s;">(not found)</span>' % colors().warn
        elif session.key == current.key:
            text += " (this)"
        return text


class DetailsPanel(QFrame):
    reveal_requested = Signal(object)
    send_requested = Signal(object, object)     # session, target provider

    def __init__(self, bridge: ContextBridge, parent=None):
        super().__init__(parent)
        self.bridge = bridge
        self.session: Session | None = None
        self.setProperty("role", "panel")
        self.setMinimumWidth(380)
        self._preview_generation = 0
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._load_preview)
        self.stack = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.stack)
        empty = label("Select a conversation to preview its messages and choose where to send it.", "muted", wrap=True)
        empty.setContentsMargins(24, 0, 24, 0)
        empty.setAlignment(Qt.AlignCenter)
        self.stack.addWidget(empty)
        self.stack.addWidget(self._build())

    def _build(self) -> QWidget:
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(18, 18, 18, 14)
        box.setSpacing(10)
        self.title = label("", "h2", wrap=True, select=True)
        self.badge = QLabel()
        self.badge.setTextFormat(Qt.RichText)
        self.detail = label("", "muted", wrap=True)
        self.badge.setWordWrap(True)
        box.addWidget(self.badge)
        box.addWidget(self.title)
        box.addWidget(self.detail)

        self.warning_box = QFrame()
        self.warning_box.setProperty("role", "banner-warn")
        warn_layout = QVBoxLayout(self.warning_box)
        warn_layout.setContentsMargins(10, 7, 10, 7)
        self.warning_text = label("", wrap=True)
        warn_layout.addWidget(self.warning_text)
        box.addWidget(self.warning_box)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.send = QPushButton()
        self.send_extra = QPushButton()
        for button in (self.send, self.send_extra):
            button.setProperty("role", "destination")
            button.setAutoDefault(False)
            actions.addWidget(button, 1)
        self.send.clicked.connect(self._primary_action)
        self.send_extra.clicked.connect(lambda: self._send(self.secondary_target))
        box.addLayout(actions)

        self.tabs = QTabWidget()
        self.preview = QTextBrowser()
        self.preview.setOpenLinks(False)
        self.preview.setAccessibleName("Recent visible messages")
        self.preview.setFrameShape(QFrame.NoFrame)
        self.tabs.addTab(self.preview, "Messages")
        self.lineage = LineageView()
        self.tabs.addTab(scroll(self.lineage), "History")
        self.workspace_host = QWidget()
        self.workspace_box = QVBoxLayout(self.workspace_host)
        self.workspace_box.setContentsMargins(0, 8, 0, 8)
        self.workspace_facts = FactGrid()
        self.workspace_notes = label("", "muted", wrap=True)
        self.workspace_box.addWidget(self.workspace_facts)
        self.workspace_box.addSpacing(6)
        self.workspace_box.addWidget(self.workspace_notes)
        self.workspace_box.addStretch(1)
        self.tabs.addTab(scroll(self.workspace_host), "Workspace")
        self.overview = FactGrid()
        overview_wrap = QWidget()
        wrap_box = QVBoxLayout(overview_wrap)
        wrap_box.setContentsMargins(0, 8, 0, 8)
        wrap_box.addWidget(self.overview)
        wrap_box.addStretch(1)
        self.tabs.addTab(scroll(overview_wrap), "Details")
        self.tabs.currentChanged.connect(self._tab_changed)
        box.addWidget(self.tabs, 1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.open_here = QPushButton("Resume")
        self.open_here.setToolTip("Open a terminal running this session's resume command")
        self.open_here.clicked.connect(self._open)
        self.copy = QPushButton("Copy command")
        self.copy.setToolTip("Copy this session's resume command")
        self.copy.clicked.connect(self._copy)
        actions.addWidget(self.open_here)
        actions.addWidget(self.copy)
        actions.addStretch(1)
        box.addLayout(actions)

        return body

    def show_session(self, s: Session | None) -> None:
        self.session = s
        self._preview_generation += 1
        self._preview_timer.stop()
        self.preview.clear()
        self._preview_loaded = False
        if s is None:
            self.stack.setCurrentIndex(0)
            return
        self.stack.setCurrentIndex(1)
        self.title.setText(s.title or "(untitled)")
        self.title.setToolTip(s.title)
        kind = "Imported" if s.imported else "Original"
        origin = (f" · from {s.origin_provider.label}" if s.origin_provider and
                  s.origin_provider is not s.provider else "")
        flags = "".join(f" · {f}" for f, on in (("archived", s.archived), ("internal agent", s.internal),
                                                ("in use", s.active)) if on)
        self.badge.setText(
            f"{pill_html(s.provider.label, provider_color(s.provider.value))}"
            f' <span style="color:{colors().muted};"> · {kind}{origin}{flags} · </span>'
            f"{pill_html(s.state.label, severity_color(s.state.severity))}")
        self.detail.setText(s.state_detail)
        notes = list(s.warnings)
        if s.duplicate_note:
            notes.append(s.duplicate_note)
        if s.active:
            notes.append(f"In use: {s.active_reason}.")
        self.warning_text.setText("\n".join(notes))
        self.warning_box.setVisible(bool(notes))
        is_antigravity = s.provider is Provider.ANTIGRAVITY
        self.primary_target = Provider.CODEX if is_antigravity else s.provider.other
        self.secondary_target = Provider.CLAUDE if is_antigravity else Provider.ANTIGRAVITY
        self._view_peer = (s.provider is Provider.CLAUDE
                           and s.state in (SyncState.UNCHANGED, SyncState.DEST_ADVANCED)
                           and s.peer_key in self.bridge.snapshot.by_key)
        for button, target in ((self.send, self.primary_target), (self.send_extra, self.secondary_target)):
            button.setText(f"Send to {target.label}")
            button.setEnabled(s.path is not None and not s.lineage_error and s.state is not SyncState.NO_TRANSCRIPT)
            button.setToolTip(f"Review the transfer to {target.label}" if button.isEnabled()
                              else s.lineage_error or "No local transcript is available.")
        if self._view_peer:
            self.send.setText("View Codex copy")
            self.send.setToolTip("Select the linked Codex conversation in this window")
            self.send.setEnabled(True)
        self.open_here.setText("Open Antigravity" if is_antigravity else f"Resume in {s.provider.label}")
        self.open_here.setToolTip("Open Antigravity Desktop" if is_antigravity else "Resume in a terminal")
        self.copy.setText("Copy session ID" if is_antigravity else "Copy command")
        self.copy.setAccessibleName(self.copy.text())
        self.copy.setToolTip("Copy this conversation's ID" if is_antigravity else "Copy the resume command")
        self._fill_overview(s)
        copies = [t for t in self.bridge.snapshot.transfers if t["status"] == "native_imported"
                  and s.key in ((t["src_provider"], t["src_id"]), (t["dst_provider"], t["dst_id"]))]
        self.lineage.fill(s, self.bridge.lineage_of(s), copies)
        self.workspace_facts.fill([("Directory", s.cwd or "(none recorded)")])
        self.workspace_notes.setText("Checking…")
        self._workspace_for = None
        self._tab_changed(self.tabs.currentIndex())

    def _fill_overview(self, s: Session) -> None:
        rows = [("Session ID", s.session_id), ("Project", s.project or "(none)")]
        if s.cwd and s.cwd != s.project:
            rows.append(("Directory", s.cwd))
        rows += [("Last activity", fmt_time(s.updated_ms)), ("Started", fmt_time(s.created_ms))]
        if s.git_branch:
            rows.append(("Branch at last turn", s.git_branch))
        if s.human_turns is not None:
            line = f"{s.human_turns} human turns"
            if s.imported and s.native_after_import is not None:
                line += f"; {s.native_after_import} added natively since import"
            rows.append(("History", line))
        if s.revisions > 1:
            rows.append(("Rollout revisions", f"{s.revisions} (shown as one conversation)"))
        if s.forked_from:
            rows.append(("Forked from", s.forked_from))
        if s.model:
            rows.append(("Model", s.model))
        if s.source:
            rows.append(("Client", s.source))
        if s.tokens_used:
            rows.append(("Tokens used (provider)", f"{s.tokens_used:,}"))
        if s.size_bytes:
            rows.append(("File size", fmt_size(s.size_bytes)))
        if s.conversation_id:
            rows.append(("Logical conversation", s.conversation_id[:13]))
        if s.path:
            rows.append(("File", _short_path(str(s.path))))
        self.overview.fill(rows)
        if s.path:
            self.overview.grid.itemAtPosition(len(rows) - 1, 1).widget().setToolTip(str(s.path))

    def _tab_changed(self, index: int) -> None:
        if index == 0 and self.session is not None and not self._preview_loaded and self.isVisible():
            self.preview.setPlainText("Loading messages…" if self.session.path else "No local transcript.")
            if self.session.path:
                self._preview_timer.start(150)
        if index == 2 and self.session is not None:
            self._load_workspace()

    def hideEvent(self, event):
        self._preview_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._tab_changed(self.tabs.currentIndex())

    def _load_preview(self) -> None:
        session, generation = self.session, self._preview_generation
        if not session or self.tabs.currentIndex() != 0 or not self.isVisible():
            return
        self._preview_loaded = True

        def read():
            source = session
            if source.provider is Provider.CODEX:
                source = self.bridge.discovery.codex_source_for_preview(source)
            return context_note.visible_messages(source)[-8:]

        def display(messages):
            if generation != self._preview_generation:
                return
            if not messages:
                self.preview.setPlainText("No visible messages in this transcript.")
                return
            parts = []
            for role, text in messages:
                who = "You" if role == "user" else session.provider.label
                color = colors().muted if role == "user" else provider_color(session.provider.value)
                excerpt = text.strip()
                if len(excerpt) > 1500:
                    excerpt = excerpt[:1500] + "…"
                content = escape(excerpt).replace("\n", "<br>")
                parts.append(f'<p><b style="color:{color}">{who}</b><br>{content}</p>')
            self.preview.setHtml("".join(parts))
            bar = self.preview.verticalScrollBar()
            bar.setValue(bar.maximum())

        def failed(message, _trace):
            if generation == self._preview_generation:
                self.preview.setPlainText(f"Could not read this conversation. {message}")

        run_task(read, on_done=display, on_failed=failed, owner=self)

    def _primary_action(self):
        if self._view_peer:
            self.reveal_requested.emit(self.session.peer_key)
        else:
            self._send(self.primary_target)

    def _load_workspace(self) -> None:
        s = self.session
        if s is None or self._workspace_for == s.key:
            return
        self._workspace_for = s.key
        run_task(lambda: (s.key, self.bridge.inspect_workspace(s)), on_done=self._workspace_ready,
                 on_failed=lambda msg, _tb: self.workspace_notes.setText(f"Could not inspect: {msg}"),
                 owner=self)

    def _workspace_ready(self, result) -> None:
        key, ws = result
        if self.session is None or self.session.key != key:
            return
        rows = [("Directory", ws.cwd or "(none recorded)")]
        if ws.is_repo:
            rows += [("Repository", ws.root), ("Branch", ws.branch or "unknown"),
                     ("HEAD", f"{ws.head} {ws.head_subject}".strip()),
                     ("Working tree", f"{ws.modified} modified, {ws.staged} staged, {ws.untracked} untracked")]
            if ws.upstream:
                rows.append(("Upstream", f"{ws.upstream}: {ws.ahead} ahead, {ws.behind} behind"))
        self.workspace_facts.fill(rows)
        self.workspace_notes.setText("\n".join(ws.notes) or "Nothing unusual found. This is live "
                                                            "repository state, not part of the transcript.")

    def _send(self, target: Provider) -> None:
        if self.session is not None:
            self.send_requested.emit(self.session, target)

    def _open(self) -> None:
        s = self.session
        if s is None:
            return
        try:
            if s.provider is Provider.ANTIGRAVITY:
                open_desktop()
            else:
                open_in_terminal(s.provider, s.session_id, s.cwd)
        except (OSError, ValueError) as err:
            self.detail.setText(str(err))

    def _copy(self) -> None:
        s = self.session
        if s is not None:
            text = (s.session_id if s.provider is Provider.ANTIGRAVITY
                    else resume_text(s.provider, s.session_id, s.cwd))
            QGuiApplication.clipboard().setText(text)
            self.copy.setText("Copied")
            QTimer.singleShot(1600, self.copy, lambda: self.copy.setText(
                "Copy session ID" if s.provider is Provider.ANTIGRAVITY else "Copy command")
                if self.session is s else None)
