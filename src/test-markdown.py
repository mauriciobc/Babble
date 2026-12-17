#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Markdown styling reaches the rendered post widgets: text-buffer tags in
InlineEmojiText and Pango markup in the notification preview."""

import os

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import sys

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk, Pango

if not os.environ.get('DISPLAY') \
        and not os.environ.get('WAYLAND_DISPLAY'):
    print('SKIP - no display available for widget rendering')
    sys.exit(77)

srcdir = os.environ.get('BABBLE_SRCDIR') or os.getcwd()
builddir = os.environ.get('BABBLE_BUILDDIR') or os.path.join(
    os.path.dirname(os.path.abspath(srcdir)), 'build')
sys.path.insert(0, os.path.dirname(os.path.abspath(srcdir)))
sys.path.insert(0, srcdir)

os.environ.setdefault('GSETTINGS_SCHEMA_DIR', os.path.join(builddir, 'data'))

from src import desktopnotify, notificationpost, statustext, textemoji

Adw.init()
Gtk.init()

failures = []


def check(name, condition):
    if condition:
        print('ok - %s' % name)
    else:
        failures.append(name)
        print('FAIL - %s' % name)


def tags_at(buffer, needle):
    text = buffer.get_text(buffer.get_start_iter(),
                           buffer.get_end_iter(), True)
    offset = text.index(needle)
    return text, buffer.get_iter_at_offset(offset).get_tags()


def has_tag(tags, predicate):
    return any(predicate(tag) for tag in tags)


body = textemoji.InlineEmojiText()
body.set_segments(statustext.parse_content(
    '<p>plain **bold** *italic* ~~del~~ `code`</p>'
    '<p>```js<br />let x = 1<br />**not bold**<br />```</p>'))
buffer = body.get_buffer()

text, tags = tags_at(buffer, 'bold')
check('markdown delimiters are not drawn',
      text == 'plain bold italic del code\nlet x = 1\n**not bold**')
check('bold markdown renders in bold',
      has_tag(tags, lambda tag: tag.props.weight == Pango.Weight.BOLD))
check('italic markdown renders in italic',
      has_tag(tags_at(buffer, 'italic')[1],
              lambda tag: tag.props.style == Pango.Style.ITALIC))
check('strike markdown strikes through',
      has_tag(tags_at(buffer, 'del')[1],
              lambda tag: tag.props.strikethrough))
check('inline code renders monospace',
      has_tag(tags_at(buffer, 'code')[1],
              lambda tag: tag.props.family == 'monospace'))
check('fenced code block renders monospace',
      has_tag(tags_at(buffer, 'let x')[1],
              lambda tag: tag.props.family == 'monospace'))
check('markdown inside a code block stays literal',
      not has_tag(tags_at(buffer, '**not bold**')[1],
                  lambda tag: tag.props.weight == Pango.Weight.BOLD))

link_body = textemoji.InlineEmojiText()
link_body.set_segments(statustext.parse_content(
    '<p><a href="https://x.test/a"><strong>bold link</strong></a></p>'))
link_buffer = link_body.get_buffer()
_, link_tags = tags_at(link_buffer, 'bold link')
check('a styled link still registers its hit range',
      link_body._href_at_offset(0) == 'https://x.test/a')
check('a styled link keeps its underline and weight',
      has_tag(link_tags, lambda tag: tag.props.weight == Pango.Weight.BOLD)
      and has_tag(link_tags, lambda tag: tag.props.underline
                  == Pango.Underline.SINGLE))

post = notificationpost.NotificationPost()
post._show(statustext.parse_content(
    '<p>**bold** *italic* ~~del~~ `code`</p>'))
markup = post.content.get_label()
check('notification preview draws bold, italic, strike and code markup',
      all(tag in markup for tag in ('<b>bold</b>', '<i>italic</i>',
                                    '<s>del</s>', '<tt>code</tt>')))

post._show(statustext.parse_content('<p>**Note**: x, a**b**c</p>'))
check('styled words in the preview keep their punctuation',
      post.content.get_label() == '<b>Note</b>: x, a<b>b</b>c')
check('a desktop notification keeps the spaces around styled words',
      desktopnotify.html_to_text('<p>hello **bold** world</p>')
      == 'hello bold world')

long_segments = statustext.parse_content('<p>**%s**</p>' % ('x' * 300))
preview = post._preview(long_segments)
check('a clipped preview keeps the segment style',
      preview and preview[-1].get('bold'))
post._show(preview)
check('the clipped bold preview still renders bold',
      '<b>' in post.content.get_label())

if failures:
    print('FAILED: %d' % len(failures))
    sys.exit(1)
print('all markdown styling checks passed')
