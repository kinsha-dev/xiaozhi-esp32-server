"""Desk digest headlines are links in Vibi Ctrl; other rows stay plain text."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).parents[1] / "ctrl_ui" / "index.html").read_text()


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_only_web_links_in_escaped_text_become_anchors():
    esc = re.search(r"esc=(s=>String.*?\[c\]\)\))", HTML).group(1)
    md = re.search(r"^const mdLinks=.*$", HTML, re.M).group(0)
    text = 'AI: [A "big" <b> deal](https://x.test/a?b=1&c=2) [bad](javascript:alert(1)) (NVDA)'
    js = f"const esc={esc};{md}\nprocess.stdout.write(mdLinks(esc({json.dumps(text)})))"
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
    assert out.count("<a ") == 1 and "<b>" not in out
    assert 'href="https://x.test/a?b=1&amp;c=2"' in out and ">A &quot;big&quot; &lt;b&gt; deal</a>" in out
    assert "[bad](javascript:alert(1)) (NVDA)" in out


def test_links_are_asked_for_by_digest_rows_only():
    assert 'r.source=="Desk digest"?{md:true}' in HTML and "v(c.md)?mdLinks(esc(v(c.text))):esc(v(c.text))" in HTML
