"""Find the embedz blocks of a Markdown document without running Pandoc."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import panflute as pf

from .config import validate_file_path

_FENCE = re.compile(r'^( {0,3})(`{3,}|~{3,})[ \t]*(.*?)[ \t]*$')
_ATTRIBUTE = re.compile(
    r'''\s*(?:
        \#(?P<id>[^\s{}"'=]+)
      | \.(?P<cls>[^\s{}"'=]+)
      | (?P<key>[^\s{}"'=#.][^\s{}"'=]*)=
        (?:"(?P<dq>(?:\\.|[^"\\])*)"|'(?P<sq>(?:\\.|[^'\\])*)'|(?P<bare>[^\s{}"']*))
      | (?P<word>[^\s{}"'=]+)
    )(?=\s|$)''',
    re.VERBOSE,
)
_LANGUAGE_PART = re.compile(
    r'^(?P<mark>:{3,})[ \t]+(?P<brace>\{[ \t]*\.)?(?P<lang>[a-z]{2}(?:-[A-Z]{2})?)(?(brace)[ \t]*\})[ \t]*\r?\n'
    r'(?P<part>(?:(?!:::).*\n)*)(?P=mark)[ \t]*(?:\r?\n|\Z)',
    re.MULTILINE,
)


def parse_info_string(info: str) -> tuple[list[str], dict[str, str]]:
    """Parse the info string of a fenced code block.

    Takes the attributes of Pandoc (``{.embedz as=name}``), a language name
    (``embedz``), and attributes without braces (``as=name format=csv``).

    Returns:
        tuple: (classes, attributes)

    Raises:
        ValueError: If the string is not a list of attributes
    """
    body = info.strip()
    if body.startswith('{') and body.endswith('}'):
        body = body[1:-1]
    body = body.strip()
    classes: list[str] = []
    attributes: dict[str, str] = {}
    pos = 0
    while pos < len(body):
        m = _ATTRIBUTE.match(body, pos)
        if not m:
            raise ValueError(f"Invalid block attributes: {info}")
        pos = m.end()
        if m['key']:
            quoted = m['dq'] if m['dq'] is not None else m['sq']
            attributes[m['key']] = (
                m['bare'] if quoted is None else re.sub(r'\\([!-/:-@\[-`{-~])', r'\1', quoted)
            )
        elif m['cls'] or m['word']:
            classes.append(m['cls'] or m['word'])
        while pos < len(body) and body[pos].isspace():
            pos += 1
    return classes, attributes


def make_block(info: str, text: str) -> pf.CodeBlock:
    """Make an embedz code block from its info string and its contents."""
    _, attributes = parse_info_string(info)
    return pf.CodeBlock(text, classes=['embedz'], attributes=attributes)


def find_blocks(text: str, metadata: Any = None) -> list[tuple[int, pf.CodeBlock]]:
    """Find the embedz blocks of a Markdown text, with their line numbers.

    Blocks inside other fenced code blocks and HTML comments are left out,
    and so are the parts in a language other than ``lang`` of the metadata.
    """
    blocks: list[tuple[int, pf.CodeBlock]] = []
    numbers: list[int] = []
    lines: list[str] = []
    for start, part in _select_parts(text, metadata):
        if not part:
            continue
        first = text.count('\n', 0, start) + 1
        part_lines = [s.removesuffix('\r') for s in part.removesuffix('\n').split('\n')]
        numbers += range(first, first + len(part_lines))
        lines += part_lines
    i = 0
    in_comment = False
    while i < len(lines):
        line = lines[i]
        if not in_comment and (m := _FENCE.match(line)):
            indent, fence, info = m.groups()
            closing = re.compile(rf'^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$')
            end = next((n for n in range(i + 1, len(lines)) if closing.match(lines[n])), None)
            if end is not None and not (fence[0] == '`' and '`' in info):
                try:
                    classes, _ = parse_info_string(info)
                except ValueError:
                    classes = []
                if 'embedz' in classes:
                    strip = re.compile(rf'^ {{0,{len(indent)}}}')
                    body = '\n'.join(strip.sub('', s) for s in lines[i + 1:end])
                    blocks.append((numbers[i], make_block(info, body)))
                i = end + 1
                continue
        # An HTML comment may go on over several lines
        rest = line
        while True:
            mark = '-->' if in_comment else '<!--'
            _, found, rest = rest.partition(mark)
            if not found:
                break
            in_comment = not in_comment
        i += 1
    return blocks


def read_document(path: str) -> str:
    """Read a Markdown file."""
    return Path(validate_file_path(path)).read_text(encoding='utf-8')


def _select_parts(text: str, metadata: Any) -> Iterator[tuple[int, str]]:
    """The parts of a text which select_language keeps, with their offsets."""
    lang = metadata.get('lang') if isinstance(metadata, dict) else None
    pos = 0
    if isinstance(lang, str):
        mine = lang.lower().split('-')
        for m in _LANGUAGE_PART.finditer(text):
            yield pos, text[pos:m.start()]
            part = m['lang'].lower().split('-')
            if part[0] == mine[0] and (len(part) < 2 or len(mine) < 2 or part[-1] == mine[-1]):
                yield m.start('part'), m['part']
            pos = m.end()
    yield pos, text[pos:]


def select_language(text: str, metadata: Any) -> str:
    """Leave out the parts in a language other than ``lang`` of the metadata.

    A part is from ``::: xx`` or ``::: {.xx}`` to ``:::``, where xx is a
    language of two letters, with or without a region.  The lines of the
    parts in the language of the document stay, without the fences.
    """
    return ''.join(part for _, part in _select_parts(text, metadata))


def required_files(metadata: Any) -> list[str]:
    """The files of ``embedz: require:`` in the metadata of a document.

    Raises:
        TypeError: If the value is not a string or a list of strings
    """
    embedz = metadata.get('embedz') if isinstance(metadata, dict) else None
    require = embedz.get('require') if isinstance(embedz, dict) else None
    if require is None:
        return []
    files = [require] if isinstance(require, str) else require
    if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
        raise TypeError("'embedz.require' must be a string or list of strings")
    return files
