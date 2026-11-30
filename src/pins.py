# SPDX-License-Identifier: GPL-3.0-or-later
"""Sidebar pins (lists, hashtags, Feed Chef recipes), kept per account.

A pin is one string in a GSettings list: ``'<account key>/<value>'``, where
the account key is ``'<instance>#<id>'`` (``accounts.account_key``). The id
alone is not an account: two servers hand out the same one. The key holds
``://`` and ``#``, so an entry is never split on ``/``; it is matched by its
prefix.

Entries written before the pairing read ``'<id>/<value>'``: a legacy entry
is one with no ``#`` (the key's separator) before its first ``/``.
``migrate_legacy`` rewrites them once, when exactly one stored account has
that id (the rule ``accounts.find_account`` applies to ``active-account``);
an ambiguous entry is left as it is and belongs to nobody. As with
``active-account``, it migrates to the survivor once the other account is
removed. It runs once at startup, before anything listens to the settings:
the rewrite emits ``changed``, so it must never run inside a sidebar
rebuild.
"""

from . import accounts

KEYS = ('favorite-lists-ids', 'favorite-tags-ids', 'favorite-feedchef-ids')


def _prefix(account):
    return accounts.account_key(account) + '/'


def pin_entry(account, value):
    """The setting entry that pins *value* for *account*."""
    return _prefix(account) + str(value)


def pinned_entries(settings, key, account):
    """The values *account* pinned under *key*, in order."""
    prefix = _prefix(account)
    return [entry[len(prefix):] for entry in settings.get_strv(key)
            if entry.startswith(prefix)]


def _legacy_head(entry):
    """The id of an entry in the form of before the pairing, or None: a
    current entry has the key's ``#`` before its first ``/``."""
    head, separator, _value = entry.partition('/')
    if not separator or not head or '#' in head:
        return None
    return head


def migrate_legacy(settings):
    """Rewrite the ``'<id>/<value>'`` entries of every pin list whose id
    names exactly one stored account (an entry that then repeats another is
    dropped); no other entry is touched. Returns how many were rewritten."""
    changed = 0
    for key in KEYS:
        entries = list(settings.get_strv(key))
        found = []
        for entry in entries:
            head = _legacy_head(entry)
            owner = accounts.find_account(settings, head) \
                if head is not None else None
            if owner is not None:
                entry = pin_entry(owner, entry.partition('/')[2])
                changed += 1
            if entry not in found or owner is None:
                found.append(entry)
        if found != entries:
            settings.set_strv(key, found)
    return changed
