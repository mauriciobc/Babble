#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A poll answer belongs to the poll it was asked for. A recycled row
rebinds its PollBox to another post while a vote or a refresh is in
flight; the answer must still reach the first post's own update, and
must not redraw the box that now shows the second poll. No network;
exits 77 (skip) without a display."""

import datetime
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


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def labels(box):
    return [w.get_label() for w in descendants(box)
            if isinstance(w, Gtk.Label)]


def hours_from_now(hours):
    when = datetime.datetime.now(datetime.timezone.utc) \
        + datetime.timedelta(hours=hours)
    return when.strftime('%Y-%m-%dT%H:%M:%S.000Z')


# (a) Results the server keeps back (votes_count null): titles and the
# reader's own mark, but no 0% and no empty bars.
hidden = poll('H', voted=True)
hidden['options'][0]['votes_count'] = None
hidden['options'][1]['votes_count'] = None
hidden['own_votes'] = [1]
hidden['expires_at'] = hours_from_now(5)
box = pollbox.PollBox()
box.set_poll(hidden, client=_Client(), ui={})
check('hidden results: no progress bar',
      not any(isinstance(w, Gtk.ProgressBar) for w in descendants(box)))
check('hidden results: no percentage',
      not any('%' in (text or '') and text.rstrip('%').isdigit()
              for text in labels(box)))
check('hidden results: the caption says when they appear',
      any('Results will be shown' in (text or '') for text in labels(box)))
check('hidden results: the own vote is still marked',
      any(isinstance(w, Gtk.Image)
          and w.get_icon_name() == 'object-select-symbolic'
          for w in descendants(box)))
# The same through Show Results on a poll the reader can still vote in.
open_hidden = poll('H2')
open_hidden['options'][0]['votes_count'] = None
box.set_poll(open_hidden, client=_Client(), ui={'poll_results': True})
check('hidden results: Show Results draws no bar either',
      not any(isinstance(w, Gtk.ProgressBar) for w in descendants(box)))

# (b) The copy was loaded before the poll ended: expires_at is past.
stale = poll('S')
stale['expires_at'] = hours_from_now(-1)
box = pollbox.PollBox()
box.set_poll(stale, client=_Client(), ui={})
check('ended poll: no vote form and no Vote button',
      not box._choices and not hasattr(box, 'vote_button'))
check('ended poll: the footer says Closed',
      any('Closed' in (text or '') for text in labels(box)))


def has_refresh(box):
    return any(isinstance(w, Gtk.Button)
               and w.get_tooltip_text() == 'Refresh Results'
               for w in descendants(box))


def ended(expired, counts, voted=False):
    result = poll('X', voted=voted)
    result['expired'] = expired
    result['expires_at'] = hours_from_now(-1)
    if counts is None:
        for option in result['options']:
            option['votes_count'] = None
    return result


def shown(candidate):
    box = pollbox.PollBox()
    box.set_poll(candidate, client=_Client(), ui={})
    return box


# A copy that is stale by the clock can still be refreshed; one the
# server confirms as ended cannot, and says why when it has no totals.
box = shown(ended(False, 3))
check('stale by the clock: Closed, no vote form, Refresh present',
      any('Closed' in (t or '') for t in labels(box))
      and not box._choices and has_refresh(box))
box = shown(ended(False, None))
check('stale by the clock, hidden: the ended caption and Refresh',
      any('Refresh to see the results' in (t or '') for t in labels(box))
      and not any('will be shown' in (t or '') for t in labels(box))
      and has_refresh(box))
box = shown(ended(True, None))
check('ended and hidden: not available, no Refresh',
      any('Results are not available' in (t or '') for t in labels(box))
      and not has_refresh(box))
box = shown(ended(True, 3))
check('ended with totals: no Refresh', not has_refresh(box))
box = shown(poll('O'))
check('an open poll keeps its Refresh', has_refresh(box))

# (c) No end date: the poll never ends and stays votable.
endless = poll('E')
endless['expires_at'] = None
box = pollbox.PollBox()
box.set_poll(endless, client=_Client(), ui={})
check('a poll with no end date can still be voted in',
      bool(box._choices) and box.vote_button.get_visible())
check('a poll with no end date says Open',
      any('Open' in (text or '') for text in labels(box)))

if failures:
    print('%d failure(s)' % len(failures))
    sys.exit(1)
print('all poll box checks passed')
