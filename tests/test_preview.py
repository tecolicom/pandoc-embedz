"""Tests for embedz-preview and embedz.require in the metadata."""

import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys

import panflute as pf
import pytest

from pandoc_embedz import document


@pytest.fixture(autouse=True)
def reset_state():
    import pandoc_embedz.filter as filter_module
    from pandoc_embedz.config import SAVED_TEMPLATES

    def clear():
        SAVED_TEMPLATES.clear()
        filter_module.GLOBAL_VARS.clear()
        filter_module.CONTROL_STRUCTURES_PARTS.clear()
    clear()
    yield
    clear()


PRE = '''Text of the preamble, not used.

```{.embedz define=list}
{% for row in data %}
- {{ row }}{{ suffix }}
{% endfor %}
```

```embedz
---
global:
  suffix: "!"
---
```
'''

CHAPTER = '''---
title: Chapter
embedz:
  require:
    - pre.md
---

# Title

```{.embedz as=list format=lines}
one
two
```

```embedz
---
global:
  suffix: "?"
---
```

```{.embedz as=list format=lines}
three
```

```{.embedz data=data.csv}
{% for row in data %}
{{ row.name }}
{% endfor %}
```
'''


@pytest.fixture
def chapter(tmp_path):
    (tmp_path / 'pre.md').write_text(PRE, encoding='utf-8')
    (tmp_path / 'data.csv').write_text('name\nWidget\n', encoding='utf-8')
    path = tmp_path / 'chapter.md'
    path.write_text(CHAPTER, encoding='utf-8')
    return path


@pytest.fixture
def filter_path(tmp_path, monkeypatch):
    """The filter as a file which Pandoc runs with python, also on Windows"""
    path = tmp_path / 'pandoc-embedz.py'
    path.write_text('from pandoc_embedz.main import main\nmain()\n', encoding='utf-8')
    monkeypatch.setenv('PATH', os.path.dirname(sys.executable), prepend=os.pathsep)
    return str(path)


@pytest.fixture
def preview(tmp_path, filter_path):
    """Run Pandoc with the filter and embedz-preview in tmp_path.

    Gives (position, status, text) of each block, without the empty lines left
    by Jinja, and the standard error.
    """
    def run(text, cwd=tmp_path, fail=False):
        r = subprocess.run(
            ['pandoc', '-f', 'commonmark_x+sourcepos', '-t', 'json', '--filter', filter_path, '-M', 'embedz-preview=true'],
            input=text, capture_output=True, text=True, encoding='utf-8', cwd=cwd)
        assert (r.returncode != 0) == fail, r.stderr
        if fail:
            return None, r.stderr
        found = []

        def walk(x):
            if isinstance(x, dict):
                if x.get('t') == 'Div' and 'embedz' in x['c'][0][1]:
                    attributes = dict(x['c'][0][2])
                    [block] = x['c'][1]
                    assert (block['t'], block['c'][0]) == ('RawBlock', 'markdown')
                    result = ''.join(s for s in block['c'][1].splitlines(True) if s.strip())
                    found.append((attributes['data-pos'], attributes['data-status'], result))
                else:
                    walk(list(x.values()))
            elif isinstance(x, list):
                for y in x:
                    walk(y)
        walk(json.loads(r.stdout)['blocks'])
        return found, r.stderr
    return run


def block(attributes, body):
    return f'```{{.embedz {attributes}}}\n{body}```\n'


class TestInfoString:
    @pytest.mark.parametrize('info, expected', [
        ('embedz', (['embedz'], {})),
        ('{.embedz as=list}', (['embedz'], {'as': 'list'})),
        ('as=list format=spaces', ([], {'as': 'list', 'format': 'spaces'})),
        ('{.embedz #id with.title="A b" x=\'c d\'}', (['embedz'], {'with.title': 'A b', 'x': 'c d'})),
        (r'{.embedz x="a \"b\" \n"}', (['embedz'], {'x': r'a "b" \n'})),
        ('{ .embedz as=月次グラフ }', (['embedz'], {'as': '月次グラフ'})),
        ('', ([], {})),
    ])
    def test_parse(self, info, expected):
        assert document.parse_info_string(info) == expected

    @pytest.mark.parametrize('info', ['{.embedz x="a}', 'a=b"c', '='])
    def test_invalid(self, info):
        with pytest.raises(ValueError, match='Invalid block attributes'):
            document.parse_info_string(info)


class TestFindBlocks:
    def found(self, text):
        return [(line, dict(e.attributes), e.text) for line, e in document.find_blocks(text)]

    def test_line_and_contents(self):
        assert self.found('a\n\n  ```{.embedz as=x}\n  one\n    two\n  ```\n') == [
            (3, {'as': 'x'}, 'one\n  two')]

    def test_outer_fence(self):
        assert self.found('````markdown\n```embedz\nx\n```\n````\n') == []
        assert self.found('````embedz\n```\nx\n```\n````\n') == [(1, {}, '```\nx\n```')]
        assert self.found('~~~embedz\n```\n~~~\n') == [(1, {}, '```')]

    def test_not_blocks(self):
        assert self.found('<!-- a\n```embedz\nx\n```\n-->\n') == []
        assert self.found('```embedz\nnot closed\n') == []
        assert self.found('```{.embedzx}\nx\n```\n') == []
        assert self.found('    ```embedz\n    x\n    ```\n') == []

    def test_line_with_parts_of_languages(self):
        text = '::: en\n```embedz\nE\n```\n:::\n::: ja\n```embedz\nJ\n```\n:::\n\f\u2028\r\n```embedz\nx\n```\n'
        found = [(line, e.text) for line, e in document.find_blocks(text, {'lang': 'ja'})]
        assert found == [(7, 'J'), (12, 'x')]

    def test_after_comment(self):
        assert self.found('<!-- a --> b <!-- c\n--> \n```embedz\nx\n```\n') == [(3, {}, 'x')]


class TestRequiredFiles:
    def test_values(self):
        assert document.required_files(None) == []
        assert document.required_files({'embedz': None}) == []
        assert document.required_files({'embedz': {'require': 'a.md'}}) == ['a.md']
        assert document.required_files({'embedz': {'require': ['a.md', 'b.md']}}) == ['a.md', 'b.md']
        with pytest.raises(TypeError):
            document.required_files({'embedz': {'require': [1]}})


class TestSelectLanguage:
    @pytest.mark.parametrize('lang,expected', [
        ('ja', 'J\n'), ('ja-JP', 'J\n'), ('en-US', 'E\n'), ('pt-BR', ''),
        (None, '::: ja\nJ\n:::\n::: en-GB\n:::\n::: en\nE\n:::\n'),
    ])
    def test_select_language(self, lang, expected):
        text = '::: ja\nJ\n:::\n::: en-GB\n:::\n::: en\nE\n:::\n'
        assert document.select_language(text, {'lang': lang} if lang else None) == expected
        assert document.select_language('::: note\nx\n:::\n', {'lang': 'ja'}) == '::: note\nx\n:::\n'

    @pytest.mark.parametrize('fence, expected', [
        ('::: {.en}', ''),
        ('::: { .en-US }', ''),
        ('::: {.ja}', 'x\n'),
        ('::: {.ja .note}', None),
        ('::: {#ja}', None),
        ('::: {.en', None),
        ('::: en}', None),
    ])
    def test_select_language_in_braces(self, fence, expected):
        text = f'{fence}\nx\n:::\n'
        assert document.select_language(text, {'lang': 'ja'}) == (text if expected is None else expected)


class TestPreview:
    def test_results(self, chapter, preview):
        found, err = preview(chapter.read_text(encoding='utf-8'))
        assert found == [
            ('10:1-14:1', 'ok', '- one!\n- two!\n'), ('15:1-21:1', 'ok', ''),
            ('22:1-25:1', 'ok', '- three?\n'), ('26:1-31:1', 'ok', 'Widget\n')]
        assert err == ''

    def test_not_parsed(self, preview):
        text = '| a |\n|--|\n{% raw %}```{.embedz}{% endraw %}\n'
        found, _ = preview('~~~embedz\n---\n---\n' + text + '~~~\n')
        assert found[0][1:] == ('ok', '| a |\n|--|\n```{.embedz}\n')

    def test_goes_on_after_an_error(self, chapter, preview):
        text = chapter.read_text(encoding='utf-8').replace('# Title\n', block('as=none format=lines', 'x\n')
            + '\n' + block('format=json', '---\n---\n{{ nothing.x.y }}\n---\n[1]\n'))
        found, err = preview(text)
        assert [s for _, s, _ in found] == ['error', 'error', 'ok', 'ok', 'ok', 'ok']
        assert "Template 'none' not found" in found[0][2]
        assert found[1][2] == "'nothing' is undefined"
        assert 'Traceback' not in err

    def test_attributes_are_kept(self, filter_path):
        r = subprocess.run(
            ['pandoc', '-f', 'markdown', '-t', 'json', '--filter', filter_path,
             '-M', 'embedz-preview=true'],
            input='```{.embedz #x .y define=t}\na\n```\n', capture_output=True, text=True, check=True)
        assert json.loads(r.stdout)['blocks'][0]['c'][0] == [
            'x', ['embedz', 'y'], [['define', 't'], ['data-status', 'ok']]]

    def test_the_document_cannot_turn_it_off(self, preview):
        found, _ = preview('---\nembedz-preview: false\n---\n\n' + block('format=lines', 'x\n'))
        assert len(found) == 1

    def test_in_a_list(self, preview):
        found, _ = preview('- a\n\n  ```embedz\n  ---\n  ---\n  x\n    y\n  ```\n')
        assert found[0][0].startswith('3:3-')
        assert found[0][1:] == ('ok', 'x\n  y\n')

    def test_paths_in_a_required_file(self, tmp_path, preview):
        """Paths are relative to the file they are written in."""
        (tmp_path / 'sub').mkdir()
        (tmp_path / 'x.csv').write_text('name\nTOP\n', encoding='utf-8')
        (tmp_path / 'sub' / 'x.csv').write_text('name\nSUB\n', encoding='utf-8')
        (tmp_path / 'pre.md').write_text(block('data=x.csv', '---\nbind:\n  top: data[0].name\n---\n'), encoding='utf-8')
        found, err = preview('---\nembedz:\n  require: ../pre.md\n---\n\n'
                             + block('data=x.csv', '{{ top }} {{ data[0].name }}\n'), cwd=tmp_path / 'sub')
        assert (found[0][1:], err) == (('ok', 'TOP SUB\n'), '')

    @pytest.mark.parametrize('template', [
        '{{ cycler.__init__.__globals__.os.popen("echo RUN").read() }}',
        '{{ "".__class__.__mro__[1].__subclasses__() }}',
    ])
    def test_sandbox(self, preview, template):
        """A document only looked at must not run a program."""
        found, _ = preview(block('format=json', f'---\n---\n{template}\n---\n[1]\n'))
        assert found[0][1] == 'error'
        assert 'is unsafe' in found[0][2]

    def test_sandbox_in_a_required_file(self, tmp_path, preview):
        (tmp_path / 'pre.md').write_text(
            block('format=json', '---\nbind:\n  x: cycler.__init__.__globals__.os.getcwd()\n---\n'), encoding='utf-8')
        found, err = preview('---\nembedz:\n  require: pre.md\n---\n\n' + block('', '---\n---\n[{{ x }}]\n'))
        assert found[0][1:] == ('ok', '[]\n')
        assert 'Warning: pre.md, line 1:' in err

    @pytest.mark.parametrize('data', ['v.db', 'v.csv'])
    def test_query_only_reads(self, tmp_path, preview, data):
        with contextlib.closing(sqlite3.connect(tmp_path / 'v.db')) as conn:
            conn.executescript('CREATE TABLE data (a); INSERT INTO data VALUES (1), (2)')
        (tmp_path / 'v.csv').write_text('a\n1\n2\n', encoding='utf-8')
        before = (tmp_path / 'v.db').read_bytes()
        queries = ['DELETE FROM data', 'DROP TABLE data', "ATTACH DATABASE 'new.db' AS e",
                   "VACUUM INTO 'new.db'", 'PRAGMA journal_mode=WAL', 'SELECT sum(a) AS a FROM data']
        found, _ = preview('\n'.join(
            block(f'data={data}', f'---\nquery: "{q}"\n---\n{{{{ data | sum(attribute="a") }}}}\n') for q in queries))
        for _, status, text in found[:-1]:
            assert status == 'error'
            assert re.search('not authorized|authorization denied', text)
        assert found[-1][1:] == ('ok', '3\n')
        assert (tmp_path / 'v.db').read_bytes() == before
        assert not (tmp_path / 'new.db').exists()

    def test_language(self, tmp_path, preview):
        """The parts in the language of the document, in all the files."""
        parts = '::: ja\n{}あ\n:::\n::: en\n{}b\n:::\n'
        (tmp_path / 'pre.md').write_text(block('define=t', parts.format('T', 'T')), encoding='utf-8')
        found, err = preview('---\nlang: ja\nembedz:\n  require: pre.md\n---\n\n'
                             + block('', '---\n---\n' + parts.format('', '') + "{% include 't' %}\n"))
        assert (found[0][1:], err) == (('ok', 'あ\nTあ\n'), '')

    def test_broken_definition_is_a_warning(self, chapter, preview):
        pre = chapter.parent / 'pre.md'
        pre.write_text('```{.embedz config=none.yml}\n```\n\n```embedz\n---\nbind:\n  x: none[0].y\n---\n```\n\n'
                       + PRE, encoding='utf-8')
        found, err = preview(chapter.read_text(encoding='utf-8'))
        assert found[0][1:] == ('ok', '- one!\n- two!\n')
        assert 'Warning: pre.md, line 1:' in err
        assert 'Warning: pre.md, line 4:' in err

    def test_missing_file(self, chapter, preview):
        (chapter.parent / 'pre.md').unlink()
        _, err = preview(chapter.read_text(encoding='utf-8'), fail=True)
        assert 'embedz.require' in err


class TestFilterRequire:
    def convert(self, path):
        from pandoc_embedz.filter import prepare, process_embedz
        doc = pf.convert_text(path.read_text(encoding='utf-8'), standalone=True)
        out = io.StringIO()
        doc = pf.run_filter(process_embedz, prepare=prepare, doc=doc, output_stream=out)
        return pf.convert_text(doc, input_format='panflute', output_format='markdown')

    def test_require(self, chapter, monkeypatch, capsys):
        monkeypatch.chdir(chapter.parent)
        result = self.convert(chapter)
        for item in ('one!', 'two!', 'three?', 'Widget'):
            assert item in result
        assert capsys.readouterr().err == ''

    def test_file_given_twice(self, chapter, monkeypatch, capsys):
        """A file which is required and also given to Pandoc is not an error."""
        monkeypatch.chdir(chapter.parent)
        chapter.write_text(CHAPTER.replace('# Title\n', PRE), encoding='utf-8')
        assert 'one!' in self.convert(chapter)
        assert 'Overwriting' not in capsys.readouterr().err

    def test_missing_file(self, chapter, monkeypatch, capsys):
        monkeypatch.chdir(chapter.parent)
        (chapter.parent / 'pre.md').unlink()
        with pytest.raises((ValueError, FileNotFoundError)):
            self.convert(chapter)
        assert 'embedz.require' in capsys.readouterr().err
