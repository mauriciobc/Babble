# SPDX-License-Identifier: GPL-3.0-or-later
"""What the peek asks of the page's widgets: whether it must wait
(``paused_by``) and which rows are laid out (``visible_rows``)."""

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw  # noqa: E402

from . import sysstate  # noqa: E402
from .statusrun import StatusRunRow  # noqa: E402


def paused_by(widget):
    """Why a peek must wait, or '': 'hidden' (the page is not on screen
    or its window is hidden), 'covered' (another page of its navigation
    view is the visible one), 'power-saver' or 'metered'."""
    root = widget.get_root()
    if not widget.get_mapped() or (
            root is not None and hasattr(root, 'get_visible')
            and not root.get_visible()):
        return 'hidden'
    nav_page = widget.get_ancestor(Adw.NavigationPage)
    view = (nav_page.get_ancestor(Adw.NavigationView)
            if nav_page is not None else None)
    if view is not None and view.get_visible_page() is not nav_page:
        return 'covered'
    monitor = sysstate.monitor()
    if monitor.get_property('power-saver'):
        return 'power-saver'
    if monitor.get_property('metered'):
        return 'metered'
    return ''


def visible_rows(widget):
    """Every row shell (``StatusRunRow``) under *widget*, on screen or
    not; the caller keeps the ones that are mapped and inside the
    viewport."""
    found = []
    stack = [widget.get_first_child()]
    while stack:
        node = stack.pop()
        while node is not None:
            if isinstance(node, StatusRunRow):
                found.append(node)
            else:
                stack.append(node.get_first_child())
            node = node.get_next_sibling()
    return found
