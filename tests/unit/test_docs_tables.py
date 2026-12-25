"""The docs hook that lets tables fit the page at every width (docs/hooks/tables.py)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

HOOK = Path(__file__).parents[2] / "docs" / "hooks" / "tables.py"
spec = importlib.util.spec_from_file_location("docs_tables_hook", HOOK)
assert spec is not None and spec.loader is not None
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

PAGE = (
    "<p>Before</p>\n<table>\n<thead>\n<tr>\n<th>Key</th>\n<th>A &amp; <code>b</code></th>\n"
    '<th style="text-align: right;">Notes</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n'
    "<td><code>x</code></td>\n<td>-</td>\n"
    '<td style="text-align: right;">Prose with <a href="y/">a link</a>, longer than a label</td>\n'
    "</tr>\n</tbody>\n</table>\n<p>After</p>"
)


def test_each_cell_names_its_column_and_the_table_keeps_its_roles():
    out = hook.on_page_content(PAGE, page=None, config=None, files=None)
    assert re.findall(r'data-label="([^"]*)"', out) == ["Key", "A &amp; b", "Notes"]
    assert '<table role="table" data-columns="3">' in out
    assert out.count('role="row"') == 2 and out.count('role="rowgroup"') == 2
    assert out.count('role="columnheader"') == 3 and out.count('role="cell"') == 3
    assert '<td class="none" role="cell" data-label="A &amp; b">-</td>' in out
    assert '<td style="text-align: right;" class="long"' in out


def test_nothing_the_reader_sees_changes():
    out = hook.on_page_content(PAGE)
    assert hook.text(out) == hook.text(PAGE) and '<a href="y/">a link</a>' in out


def test_only_long_code_may_break():
    long, short = "spec.settings_as(self.Settings)", "hil run --only hardware"
    page = PAGE.replace("<code>x</code>", f"<code>{long}</code> <code>{short}</code>")
    out = hook.on_page_content(page)
    assert "spec.<wbr>settings_<wbr>as(<wbr>self.<wbr>Settings)" in out
    assert '<code>hil run <span class="flag">--only</span> hardware</code>' in out


def test_highlighted_code_with_line_numbers_is_left_alone():
    code = '<table class="highlighttable"><tr><td>1</td></tr></table>'
    assert hook.on_page_content(code) == code
