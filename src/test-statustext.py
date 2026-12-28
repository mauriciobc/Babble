# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the status text layer (no display, no network).

Split out of ``timeline.py`` precisely so this can run headless: the
parsing and the timestamps are worth pinning on their own, without
standing up a window to reach them.
"""

import datetime
import locale
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

# The GSettings fallback is read from a schema compiled here, never from
# the desktop's own settings.
os.environ['GSETTINGS_BACKEND'] = 'memory'

srcdir = os.environ.get('BABBLE_SRCDIR', os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

from src import statustext
from src.statustext import (STATS_DAYS, clock_format,
                            compact_count, format_time, history_totals,
                            is_hashtag, is_launchable_uri, is_web_link,
                            parse_content, relative_time, segments_text,
                            shorten_url_text)

from gi.repository import Gio, GLib

INTERFACE_SCHEMA = '''<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.gnome.desktop.interface"
          path="/org/gnome/desktop/interface/">
    <key name="clock-format" type="s"><default>'12h'</default></key>
  </schema>
</schemalist>
'''


def text_of(segments):
    return ''.join(segment['text'] for segment in segments)


class TestParseContent(unittest.TestCase):
    def test_a_paragraph_becomes_a_line_break(self):
        segments = parse_content('<p>one</p><p>two</p>')
        self.assertIn('\n', text_of(segments))
        self.assertEqual(text_of(segments).replace('\n', ''), 'onetwo')

    def test_a_br_is_marked_so_renderers_keep_the_break(self):
        segments = parse_content('a<br>b')
        self.assertTrue(any(s.get('br') for s in segments))

    def test_links_keep_their_href_and_escapes_are_resolved(self):
        segments = parse_content('<a href="https://x.test/a">caf&eacute;</a>')
        link = next(s for s in segments if s['href'])
        self.assertEqual(link['href'], 'https://x.test/a')
        self.assertEqual(link['text'], 'café')

    def test_a_hashtag_anchor_is_marked_and_its_text_kept(self):
        # The status payload's tags are normalized, and a server may not
        # link tags through /tags/, so the class is the only reliable
        # signal that this anchor is a hashtag.
        segments = parse_content(
            '<p><a class="mention hashtag" rel="tag" '
            'href="https://x.test/tags/K%C3%BCnstlicheIntelligenz">'
            '#KünstlicheIntelligenz</a></p>')
        link = next(s for s in segments if s['href'])
        self.assertTrue(link.get('hashtag'))
        self.assertEqual(link['text'], '#KünstlicheIntelligenz')

    def test_a_hashtag_anchor_off_the_tags_path_is_marked(self):
        segments = parse_content(
            '<p><a class="hashtag" '
            'href="https://app.wafrn.net/dashboard/search/photo%20friday">'
            '#photo-friday</a></p>')
        link = next(s for s in segments if s['href'])
        self.assertTrue(link.get('hashtag'))

    def test_an_ordinary_link_is_not_marked(self):
        segments = parse_content(
            '<a href="https://x.test/a">#notatag</a>')
        self.assertFalse(segments[0].get('hashtag'))

    def test_the_hashtag_flag_survives_the_same_href_merge(self):
        segments = parse_content(
            '<a class="hashtag" href="https://x.test/tags/a">#a</a> '
            '<a class="hashtag" href="https://x.test/tags/a">#b</a>')
        link = next(s for s in segments if s['href'])
        self.assertTrue(link.get('hashtag'))
        self.assertEqual(link['text'], '#a #b')

    def test_a_script_body_never_reaches_the_text(self):
        # The status content is untrusted: a <script> whose text were
        # kept would be rendered as the post's own words.
        self.assertNotIn('alert', text_of(parse_content(
            '<p>a</p><script>alert(1)</script>')))

    def test_tagless_text_is_not_dropped(self):
        # HTMLParser does not flush a trailing run of plain text that no
        # tag follows; that silently emptied field values.
        self.assertEqual(text_of(parse_content('just words')), 'just words')

    def test_an_empty_body_yields_nothing(self):
        self.assertEqual(parse_content(''), [])
        self.assertEqual(parse_content(None), [])

    def test_inline_markdown_becomes_styled_segments(self):
        segments = parse_content(
            '<p>text **bold** *italic* ~~del~~ `code`</p>')
        styled = {s['text']: s for s in segments if s['text'] != 'text'}
        self.assertEqual(text_of(segments).replace(' ', ''),
                         'textbolditalicdelcode')
        self.assertTrue(styled['bold'].get('bold'))
        self.assertTrue(styled['italic'].get('italic'))
        self.assertTrue(styled['del'].get('strike'))
        self.assertTrue(styled['code'].get('code'))
        self.assertNotIn('**', text_of(segments))
        self.assertNotIn('~~', text_of(segments))

    def test_markdown_emphasis_and_nesting_combine(self):
        both = next(s for s in parse_content('<p>***both***</p>')
                    if s['text'] == 'both')
        self.assertTrue(both.get('bold') and both.get('italic'))
        segments = parse_content('<p>**a *b* c**</p>')
        inner = next(s for s in segments if s['text'] == 'b')
        self.assertTrue(inner.get('bold') and inner.get('italic'))

    def test_server_html_formatting_becomes_styled_segments(self):
        segments = parse_content(
            '<p><strong>bold</strong> <em>it</em> <del>gone</del> '
            '<code>x**y**</code></p>')
        styled = {s['text']: s for s in segments}
        self.assertTrue(styled['bold'].get('bold'))
        self.assertTrue(styled['it'].get('italic'))
        self.assertTrue(styled['gone'].get('strike'))
        self.assertTrue(styled['x**y**'].get('code'))
        self.assertFalse(styled['x**y**'].get('bold'))

    def test_fenced_code_block_keeps_lines_and_protects_markdown(self):
        segments = parse_content(
            '<p>before</p><p>```ts<br />let x = 1<br />**not bold**<br />'
            '```</p>')
        block = next(s for s in segments if s.get('code_block'))
        self.assertEqual(block['text'], 'let x = 1\n**not bold**')
        self.assertFalse(block.get('bold'))
        self.assertNotIn('```', text_of(segments))

    def test_fenced_code_block_without_tags_and_with_tildes(self):
        blocks = [s['text'] for s in parse_content(
            '```\na < b\n```\n~~~js\nc\n~~~') if s.get('code_block')]
        self.assertEqual(blocks, ['a < b', 'c'])

    def test_inline_code_protects_markup_and_entities(self):
        segments = parse_content('<p>`a &lt; b **x**`</p>')
        code = next(s for s in segments if s.get('code'))
        self.assertEqual(code['text'], 'a < b **x**')
        self.assertFalse(code.get('bold'))

    def test_styled_link_keeps_href_and_its_style(self):
        segments = parse_content(
            '<a href="https://x.test/a"><strong>bold link</strong></a>')
        link = next(s for s in segments if s['href'])
        self.assertEqual(link['text'], 'bold link')
        self.assertTrue(link.get('bold'))
        # Adjacent pieces with the same href but another style must not merge.
        segments = parse_content(
            '<a href="https://x.test/a"><strong>a</strong>b</a>')
        self.assertEqual([s['text'] for s in segments], ['a', 'b'])

    def test_unclosed_markdown_stays_literal(self):
        segments = parse_content('<p>**unclosed and *also</p>')
        self.assertEqual(text_of(segments), '**unclosed and *also')
        self.assertFalse(any(s.get('bold') or s.get('italic')
                             for s in segments))

    def test_asterisks_that_do_not_touch_a_word_stay_literal(self):
        for html, text in (
                ('<p>rename *.py and *.txt</p>', 'rename *.py and *.txt'),
                ('<p>def f(*args, **kwargs): pass</p>',
                 'def f(*args, **kwargs): pass'),
                ('<p>2 * 3 * 4 = 24</p>', '2 * 3 * 4 = 24'),
                ('<p>a ~~ b ~~ c</p>', 'a ~~ b ~~ c')):
            segments = parse_content(html)
            self.assertEqual(text_of(segments), text, html)
            self.assertFalse(any(s.get('italic') or s.get('bold')
                                 or s.get('strike') for s in segments),
                             html)

    def test_nested_emphasis_still_closes_on_its_own_marker(self):
        segments = parse_content('<p>*a **b** c*</p>')
        styled = {s['text']: s for s in segments}
        self.assertTrue(styled['a'].get('italic'))
        self.assertTrue(styled['b'].get('bold') and styled['b'].get('italic'))
        self.assertTrue(styled['c'].get('italic'))

    def test_closing_run_may_carry_an_extra_star(self):
        for html, text, flag in (
                ('<p>**bold***</p>', 'bold', 'bold'),
                ('<p>*italic**</p>', 'italic', 'italic')):
            segments = parse_content(html)
            styled = next(s for s in segments if s['text'] == text)
            self.assertTrue(styled.get(flag), html)
            self.assertEqual(text_of(segments), text + '*', html)
            self.assertEqual(segments[-1]['text'], '*', html)
            self.assertFalse(segments[-1].get(flag), html)

    def test_extra_closing_star_closes_the_outer_emphasis_too(self):
        segments = parse_content('<p>*a **b***</p>')
        styled = {s['text']: s for s in segments}
        self.assertTrue(styled['a'].get('italic'))
        self.assertTrue(styled['b'].get('bold') and styled['b'].get('italic'))
        self.assertEqual(segments_text(segments), 'a b')

    def test_markdown_does_not_restyle_or_split_link_text(self):
        segments = parse_content(
            '<p><a href="https://ex.test/a~~b~~c">ex.test/a~~b~~c</a></p>')
        self.assertEqual([s['text'] for s in segments], ['ex.test/a~~b~~c'])
        self.assertFalse(segments[0].get('strike'))


class TestSegmentsText(unittest.TestCase):
    def text(self, html, **kwargs):
        return segments_text(parse_content(html), **kwargs)

    def test_styled_words_keep_their_spacing_and_punctuation(self):
        self.assertEqual(self.text('<p>hello **bold** world</p>'),
                         'hello bold world')
        self.assertEqual(self.text('<p>hello <strong>bold</strong> world</p>'),
                         'hello bold world')
        self.assertEqual(self.text('<p>**Note**: x, a**b**c</p>'),
                         'Note: x, abc')

    def test_links_are_spaced_and_can_be_rewritten(self):
        html = '<p>see <a href="https://x.test/a">x.test/a</a>.</p>'
        self.assertEqual(self.text(html), 'see x.test/a.')
        self.assertEqual(self.text(html, link_text=str.upper),
                         'see X.TEST/A.')

    def test_breaks_become_the_newline_text(self):
        html = '<p>one</p><p>two<br>three</p><p>```<br>a<br>b<br>```</p>'
        self.assertEqual(self.text(html), 'one\ntwo\nthree\na\nb')
        self.assertEqual(self.text(html, newline=' '), 'one two three a b')

    def test_segments_without_flags_are_spaced(self):
        self.assertEqual(segments_text([{'text': 'a', 'href': None},
                                        {'text': 'b', 'href': None}]),
                         'a b')


class TestHashtag(unittest.TestCase):
    def test_a_tag_link_is_a_hashtag(self):
        self.assertTrue(is_hashtag(
            {'href': 'https://x.test/tags/rust', 'text': '#rust'}))

    def test_an_ordinary_link_is_not(self):
        self.assertFalse(is_hashtag(
            {'href': 'https://x.test/@me', 'text': 'me'}))


class TestWebLink(unittest.TestCase):
    def test_http_and_https_may_be_launched(self):
        for uri in ('https://x.test/a', 'http://x.test', 'HTTPS://X.test/'):
            self.assertTrue(is_web_link(uri), uri)

    def test_other_schemes_never_reach_the_launcher(self):
        # What a server that does not sanitise its HTML could serve.
        for uri in ('javascript:alert(1)', 'file:///etc/passwd',
                    'smb://host/share', 'babble://oauth/callback?code=x',
                    'data:text/html,x', 'https:no-host', '', None):
            self.assertFalse(is_web_link(uri), uri)

    def test_a_backslash_is_a_slash_whatever_surrounds_the_scheme(self):
        # A browser strips leading spaces and every tab before it reads
        # the scheme, then treats the backslash as a slash: all three
        # open evil.test, so the gate must not see bank.test.
        for uri in ('https://evil.test\\@bank.test',
                    ' https://evil.test\\@bank.test',
                    'https\t://evil.test\\@bank.test',
                    '\x01\nhttps://evil.test\\@bank.test'):
            self.assertTrue(is_web_link(uri), repr(uri))
            self.assertEqual(
                statustext.url_host(statustext.split_url(uri)),
                'evil.test', repr(uri))

    def test_a_malformed_address_is_refused_not_raised(self):
        # urlsplit raises ValueError on an unmatched '['.
        self.assertFalse(is_web_link('https://[oops/x'))

    def test_mailto_is_not_a_web_link(self):
        self.assertFalse(is_web_link('mailto:a@b.c'))


class TestLaunchableUri(unittest.TestCase):
    def test_http_and_https_are_launchable(self):
        for uri in ('https://x.test/a', 'http://x.test'):
            self.assertTrue(is_launchable_uri(uri), uri)

    def test_mailto_with_an_address_is_launchable(self):
        self.assertTrue(is_launchable_uri('mailto:a@b.c'))

    def test_empty_mailto_is_not_launchable(self):
        self.assertFalse(is_launchable_uri('mailto:'))
        self.assertFalse(is_launchable_uri('mailto:?subject=hi'))

    def test_dangerous_schemes_stay_out(self):
        for uri in ('file:///etc/passwd', 'javascript:alert(1)',
                    'data:text/html,x', 'smb://host/share'):
            self.assertFalse(is_launchable_uri(uri), uri)


class TestShortenUrl(unittest.TestCase):
    def test_the_host_and_path_are_kept(self):
        self.assertEqual(
            shorten_url_text('https://example.test/a/b'),
            'example.test/a/b')

    def test_a_long_url_is_truncated_to_one_line(self):
        out = shorten_url_text('https://example.test/' + 'x' * 200)
        self.assertLessEqual(len(out), 43)
        self.assertTrue(out.endswith('…'))

    def test_credentials_never_disguise_the_host(self):
        self.assertEqual(
            shorten_url_text('https://bank.test:pw@evil.test/login'),
            'evil.test/login')
        # Long enough to be truncated: the real host must still lead.
        out = shorten_url_text(
            'https://bank.test.verify.account.example.com@evil.test/x')
        self.assertTrue(out.startswith('evil.test'), out)

    def test_a_backslash_ends_the_host_as_in_a_browser(self):
        # A browser opens evil.test here; the label must say so.
        self.assertEqual(shorten_url_text('https://evil.test\\@bank.test/x'),
                         'evil.test/@bank.test/x')

    def test_a_malformed_url_is_left_alone(self):
        self.assertEqual(shorten_url_text('https://[oops/x'),
                         'https://[oops/x')

    def test_the_port_is_kept(self):
        self.assertEqual(shorten_url_text('https://u@example.test:8443/a'),
                         'example.test:8443/a')

    def test_something_that_is_not_a_url_is_left_alone(self):
        self.assertEqual(shorten_url_text('not a url'), 'not a url')


class TestParseTime(unittest.TestCase):
    """The one ISO-8601 reader.

    Four modules had their own before this, and two disagreed about
    whether a stamp with no offset was an error or UTC. Every timestamp
    the API sends is UTC, so the shared answer is: read a naive one as
    UTC, and never raise on anything.
    """

    def test_a_zulu_stamp(self):
        self.assertEqual(
            statustext.parse_time('2026-10-13T12:00:00.000Z'),
            datetime.datetime(2026, 10, 13, 12, 0,
                               tzinfo=datetime.timezone.utc))

    def test_an_offset_is_kept(self):
        moment = statustext.parse_time('2026-10-13T08:00:00-04:00')
        self.assertIsNotNone(moment)
        self.assertEqual(moment.utcoffset(), datetime.timedelta(hours=-4))

    def test_a_stamp_with_no_offset_is_utc(self):
        # The disagreement this replaced: filters.py returned None here
        # while timeline.py assumed UTC.
        self.assertEqual(
            statustext.parse_time('2026-10-13T12:00:00'),
            datetime.datetime(2026, 10, 13, 12, 0,
                               tzinfo=datetime.timezone.utc))

    def test_nonsense_is_none_rather_than_an_exception(self):
        for value in ('not a time', '', None, 42, [], '2026-13-45'):
            self.assertIsNone(statustext.parse_time(value), value)

    def test_the_dependent_readers_agree(self):
        # relative_time and the timeline's own helpers all go through
        # this now; a stamp none of them can read is a bug in one place.
        self.assertEqual(
            statustext.parse_time('2026-10-13T12:00:00Z'),
            datetime.datetime(2026, 10, 13, 12, 0,
                               tzinfo=datetime.timezone.utc))


class TestRelativeTime(unittest.TestCase):
    """The unit suffixes are part of the string, but the digits are not:
    the result is translated, so assert the shape, never an exact text."""

    @staticmethod
    def _ago(**delta):
        moment = datetime.datetime.now(datetime.timezone.utc) \
            - datetime.timedelta(**delta)
        return moment.replace(microsecond=0).isoformat()

    def test_a_recent_post_is_counted_in_seconds(self):
        self.assertTrue(
            re.fullmatch(r'\d+s', relative_time(self._ago(seconds=42))))

    def test_a_post_of_minutes_is_counted_in_minutes(self):
        self.assertTrue(
            re.fullmatch(r'\d+m', relative_time(self._ago(minutes=5))))

    def test_a_post_of_hours_is_counted_in_hours(self):
        self.assertTrue(
            re.fullmatch(r'\d+h', relative_time(self._ago(hours=3))))

    def test_a_post_of_days_is_counted_in_days(self):
        self.assertTrue(
            re.fullmatch(r'\d+d', relative_time(self._ago(days=12))))

    def test_an_old_post_carries_a_year(self):
        # Older than a year it becomes a month and year, whose month name
        # is translated -- so only the year is safe to assert on.
        self.assertIn('2020', relative_time('2020-01-01T12:00:00Z'))

    def test_a_timestamp_in_the_future_does_not_go_negative(self):
        moment = datetime.datetime.now(datetime.timezone.utc) \
            + datetime.timedelta(hours=1)
        self.assertEqual(
            relative_time(moment.replace(microsecond=0).isoformat()), '0s')

    def test_a_broken_timestamp_does_not_raise(self):
        for value in (None, '', 'not a date'):
            self.assertEqual(relative_time(value), '')


class ClockState(unittest.TestCase):
    """Saves and restores the module's clock cache, so a test can set
    it -- or the bus and schema lookups behind it -- freely."""

    NAMES = ('_clock_format', '_clock_subscription', '_clock_settings',
             '_clock_live', '_session_bus_async', '_schema_source')

    def setUp(self):
        self._saved = {name: getattr(statustext, name)
                       for name in self.NAMES}

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(statustext, name, value)


class TestFormatTime(ClockState):
    """The format strings are translatable, so assert the time part --
    computed from the same local time -- and the year, not exact text."""

    MOMENT = GLib.DateTime.new_utc(2026, 10, 9, 14, 47, 0)

    def setUp(self):
        super().setUp()
        local = self.MOMENT.to_local()
        self.hour, self.minute = local.get_hour(), local.get_minute()

    def test_24_hour_time_with_date(self):
        statustext._clock_format = '24h'
        text = format_time(self.MOMENT)
        self.assertIn('2026', text)
        self.assertTrue(text.endswith('%02d:%02d' % (self.hour, self.minute)))

    def test_24_hour_time_alone(self):
        statustext._clock_format = '24h'
        self.assertEqual(format_time(self.MOMENT, with_date=False),
                         '%02d:%02d' % (self.hour, self.minute))

    def test_12_hour_time_with_date(self):
        statustext._clock_format = '12h'
        text = format_time(self.MOMENT)
        self.assertIn('2026', text)
        self.assertIn(', %d:%02d' % (self.hour % 12 or 12, self.minute), text)

    def test_12_hour_time_alone(self):
        statustext._clock_format = '12h'
        text = format_time(self.MOMENT, with_date=False)
        self.assertTrue(text.startswith('%d:%02d' % (self.hour % 12 or 12,
                                                     self.minute)))

    def test_an_aware_datetime_reads_like_a_glib_one(self):
        statustext._clock_format = '24h'
        moment = datetime.datetime(2026, 10, 9, 14, 47,
                                   tzinfo=datetime.timezone.utc)
        self.assertEqual(format_time(moment), format_time(self.MOMENT))

    def test_no_moment_is_no_text(self):
        self.assertEqual(format_time(None), '')


class TestClockFormat(ClockState):
    def setUp(self):
        super().setUp()
        statustext._clock_format = None
        statustext._session_bus_async = lambda callback: callback(None)

    def test_no_bus_and_no_schema_is_24_hour(self):
        lookups = []

        def no_source():
            lookups.append(True)
            return None
        statustext._schema_source = no_source
        self.assertEqual(clock_format(), '24h')
        self.assertEqual(clock_format(), '24h')
        self.assertEqual(len(lookups), 1, 'read once, then cached')

    @unittest.skipUnless(shutil.which('glib-compile-schemas'),
                         'needs glib-compile-schemas')
    def test_no_bus_falls_back_to_gsettings(self):
        with tempfile.TemporaryDirectory() as schemas:
            with open(os.path.join(schemas, 'interface.gschema.xml'),
                      'w') as handle:
                handle.write(INTERFACE_SCHEMA)
            subprocess.run(['glib-compile-schemas', schemas], check=True)
            source = Gio.SettingsSchemaSource.new_from_directory(
                schemas, None, False)
        statustext._schema_source = lambda: source
        self.assertEqual(clock_format(), '12h')
        # A change to the setting reaches the cache.
        statustext._clock_settings.set_string('clock-format', '24h')
        self.assertEqual(clock_format(), '24h')

    def test_a_portal_change_updates_the_cache(self):
        statustext._clock_format = '24h'

        def changed(namespace, key, value):
            statustext._on_portal_setting_changed(
                None, None, None, None, None,
                GLib.Variant('(ssv)', (namespace, key,
                                       GLib.Variant('s', value))))
        changed('org.gnome.desktop.interface', 'clock-format', '12h')
        self.assertEqual(clock_format(), '12h')
        changed('org.gnome.desktop.interface', 'color-scheme', '24h')
        self.assertEqual(clock_format(), '12h')
        changed('org.gnome.desktop.interface', 'clock-format', 'bogus')
        self.assertEqual(clock_format(), '24h')


class TestCompactCount(unittest.TestCase):
    def setUp(self):
        self._numeric = locale.setlocale(locale.LC_NUMERIC)
        locale.setlocale(locale.LC_NUMERIC, 'C')

    def tearDown(self):
        locale.setlocale(locale.LC_NUMERIC, self._numeric)

    def test_small_counts_are_the_plain_number(self):
        self.assertEqual(compact_count(0), '0')
        self.assertEqual(compact_count(7), '7')
        self.assertEqual(compact_count(999), '999')

    def test_thousands_drop_a_zero_decimal(self):
        self.assertEqual(compact_count(1000), '1K')
        self.assertEqual(compact_count(1049), '1K')
        self.assertEqual(compact_count(12000), '12K')

    def test_thousands_keep_one_decimal(self):
        self.assertEqual(compact_count(3400), '3.4K')
        self.assertEqual(compact_count(12345), '12.3K')

    def test_a_half_decimal_rounds_by_python_round(self):
        # 1050 / 1000 is 1.05, which is a little above the midpoint as a
        # float, so round(x, 1) gives 1.1; it must not crash either way.
        self.assertEqual(compact_count(1050), '1.1K')

    def test_rounding_up_to_1000_K_moves_to_the_next_unit(self):
        self.assertEqual(compact_count(999950), '1M')
        self.assertEqual(compact_count(999949), '999.9K')

    def test_millions_and_billions(self):
        self.assertEqual(compact_count(1000000), '1M')
        self.assertEqual(compact_count(2100000), '2.1M')
        self.assertEqual(compact_count(1000000000), '1B')
        self.assertEqual(compact_count(1200000000), '1.2B')

    def test_none_and_negatives_count_as_zero(self):
        self.assertEqual(compact_count(None), '0')
        self.assertEqual(compact_count(-5), '0')

    def test_pt_BR_uses_the_decimal_comma(self):
        try:
            locale.setlocale(locale.LC_NUMERIC, 'pt_BR.UTF-8')
        except locale.Error:
            self.skipTest('pt_BR.UTF-8 locale is not installed')
        self.assertEqual(compact_count(3400), '3,4K')
        self.assertEqual(compact_count(2100000), '2,1M')
        self.assertEqual(compact_count(999), '999')


class HistoryTotalsTest(unittest.TestCase):
    HISTORY = [{'uses': '5', 'accounts': '3'}, {'uses': '4', 'accounts': '2'},
               {'uses': '100', 'accounts': '50'}]

    def test_sums_the_newest_days_only(self):
        self.assertEqual(STATS_DAYS, 2)
        self.assertEqual(history_totals(self.HISTORY), (9, 5))
        self.assertEqual(history_totals(self.HISTORY, days=1), (5, 3))

    def test_missing_history_is_zero(self):
        self.assertEqual(history_totals(None), (0, 0))
        self.assertEqual(history_totals([]), (0, 0))
        self.assertEqual(history_totals([{}]), (0, 0))


if __name__ == '__main__':
    unittest.main()
