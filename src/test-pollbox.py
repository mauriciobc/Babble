#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A poll answer belongs to the poll it was asked for. A recycled row
rebinds its PollBox to another post while a vote or a refresh is in
flight; the answer must still reach the first post's own update, and
must not redraw the box that now shows the second poll. No network;
exits 77 (skip) without a display."""

import os
# Never the user's real dconf.
os.environ.setdefault('GSETTINGS_BACKEND', 'memory')
import sys

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from gi.repository import Gtk  # noqa: E402

from src import pollbox  # noqa: E402

failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


class _Client:
    token = 'secret'


def poll(poll_id, votes=0, voted=False):
    return {'id': poll_id, 'multiple': False, 'expired': False,
            'voted': voted, 'votes_count': votes, 'voters_count': votes,
            'options': [{'title': 'yes', 'votes_count': votes},
                        {'title': 'no', 'votes_count': 0}]}


pending = []


def fake_async(client, poll_id, *args, callback=None, **_kwargs):
    pending.append((poll_id, callback))


real = (pollbox.polls.vote_async, pollbox.polls.vote_finish,
        pollbox.polls.get_async, pollbox.polls.get_finish)
pollbox.polls.vote_async = fake_async
pollbox.polls.get_async = fake_async
pollbox.polls.vote_finish = lambda client, result: result
pollbox.polls.get_finish = lambda client, result: result


def deliver(index, answer):
    _poll_id, callback = pending[index]
    callback(None, answer)


def first_check_button(box):
    child = box.get_first_child()
    return child if isinstance(child, Gtk.CheckButton) else None


try:
    for kind in ('vote', 'refresh'):
        del pending[:]
        a_updates, b_updates = [], []
        box = pollbox.PollBox()
        client = _Client()
        box.set_poll(poll('A'), client=client, ui={},
                     on_update=a_updates.append)
        if kind == 'vote':
            box._choices[0].set_active(True)
            box._on_vote(None)
        else:
            box._on_refresh(None)
        check('%s: the request is for poll A' % kind,
              [p for p, _cb in pending] == ['A'])

        # The row is recycled for post B while A's answer is on its way.
        box.set_poll(poll('B'), client=client, ui={},
                     on_update=b_updates.append)
        form = list(box._choices)
        deliver(0, poll('A', votes=5, voted=True))

        check('%s: post A receives its own answer' % kind,
              len(a_updates) == 1 and a_updates[0]['votes_count'] == 5)
        check('%s: post B is not told about A' % kind, b_updates == [])
        check('%s: the box still shows B and its form is intact' % kind,
              box._poll['id'] == 'B' and box._choices == form
              and first_check_button(box) is not None)

        # While the box still shows A, the answer redraws it as before.
        box.set_poll(poll('A'), client=client, ui={},
                     on_update=a_updates.append)
        if kind == 'vote':
            box._choices[0].set_active(True)
            box._on_vote(None)
        else:
            box._on_refresh(None)
        deliver(1, poll('A', votes=7, voted=True))
        check('%s: the same poll is redrawn' % kind,
              box._poll['votes_count'] == 7 and not box._choices)
        box.set_poll(None)
finally:
    (pollbox.polls.vote_async, pollbox.polls.vote_finish,
     pollbox.polls.get_async, pollbox.polls.get_finish) = real

# A rebuilt form has its own Vote button, which a stale timeout from the
# old one must not be able to reach.
box = pollbox.PollBox()
box.set_poll(poll('A'), client=_Client(), ui={})
old_button = box.vote_button
box.set_poll(poll('B'), client=_Client(), ui={})
box._choices[0].set_active(True)
check('the new form has its own Vote button',
      box.vote_button is not old_button and box.vote_button.get_sensitive())

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
print('all poll box checks passed')
