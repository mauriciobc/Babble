#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Each optional Feed Chef dependency, knocked out in turn (plan C3).

The Flatpak bundles numpy, py3langid, kmedoids and segno, so this
covers dev installs, distro packages and a broken update: for each
name, simulate the import failure the way test-feedchef-langguess and
test-feedchef-builder already do (``deps._modules[name] = None`` plus a
recorded reason -- ``deps.get`` then answers None without importing),
and assert the feature that owns the dependency degrades to its
documented fallback with no exception escaping. Needs no display."""

import os
import sys
import unittest

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') \
    or os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from testkit.base import BabbleTestCase

from src.feedchef import cluster, deps, langguess, qrcode, sentiment

REASON = 'ImportError: simulated missing (plan C3)'


def post(number, text='hello world this is a post'):
    return {'id': str(number), 'content': '<p>%s</p>' % text,
            'account': {'id': str(number), 'acct': 'user%d' % number},
            'tags': [], 'created_at': '2026-01-01T00:00:00.000Z'}


class _Mod:
    cluster_strategy = 'best_score'
    max_per_cluster = 1


class DepsMissing(BabbleTestCase):
    def setUp(self):
        super().setUp()
        self.saved = {name: (deps._modules.get(name, 'unset'),
                             deps._reasons.get(name, 'unset'))
                      for name in deps.NAMES}

    def tearDown(self):
        for name, (module, reason) in self.saved.items():
            if module == 'unset':
                deps._modules.pop(name, None)
            else:
                deps._modules[name] = module
            if reason == 'unset':
                deps._reasons.pop(name, None)
            else:
                deps._reasons[name] = reason
        langguess._memo.clear()

    def knock_out(self, *names):
        for name in names:
            deps._modules[name] = None
            deps._reasons[name] = REASON

    def test_numpy_and_kmedoids_grouping_is_unavailable_not_an_error(self):
        posts = [post(n) for n in range(20)]
        for missing in (('numpy',), ('kmedoids',), ('numpy', 'kmedoids')):
            with self.subTest(missing=missing):
                self.knock_out(*missing)
                outcome = cluster.run(posts, _Mod(),
                                      score_of=lambda _s: 0.0,
                                      tie_key=lambda s: s['id'])
                self.check('without %s grouping keeps every post'
                           % ','.join(missing),
                           outcome.status == 'unavailable'
                           and outcome.kept == posts
                           and bool(outcome.reason))
                deps._modules.pop(missing[0], None)

    def test_py3langid_language_guessing_is_unavailable(self):
        self.knock_out('py3langid')
        langguess._memo.clear()
        status, reason = langguess.status()
        self.check('without py3langid the status names the reason',
                   status == 'unavailable' and reason == REASON)
        self.check('without py3langid nothing is guessed or scored',
                   langguess.guess(post(1)) is None
                   and sentiment.score_status(post(1)) is None)

    def test_segno_qr_code_raises_noqr(self):
        self.knock_out('segno')
        try:
            qrcode.render('https://example.org/share/1')
        except qrcode.NoQr as error:
            self.check('without segno render raises NoQr naming the reason',
                       'simulated' in str(error))
        else:
            self.fail('qrcode.render without segno must raise NoQr')

    def test_all_missing_at_once_still_answers(self):
        self.knock_out(*deps.NAMES)
        self.check('unavailable_reason names the first missing dependency',
                   deps.unavailable_reason(*deps.NAMES) == REASON)
        outcome = cluster.run([post(n) for n in range(20)], _Mod(),
                              score_of=lambda _s: 0.0,
                              tie_key=lambda s: s['id'])
        self.check('with every dependency gone grouping keeps all posts',
                   outcome.status == 'unavailable'
                   and len(outcome.kept) == 20)


if __name__ == '__main__':
    unittest.main()
