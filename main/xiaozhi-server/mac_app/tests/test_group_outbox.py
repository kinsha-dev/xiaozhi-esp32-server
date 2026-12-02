import re
import subprocess
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_runs_of_progress_messages_fold_behind_a_toggle():
    assert "function groupRuns(out,min=3)" in HTML and "earlier messages" in HTML and ".ghide:not(.pinned)" in HTML


def test_group_logic_keeps_newest_open():
    fn = re.search(r"function groupRuns\(.*?\n.*?\}\}\n", HTML, re.S).group(0)
    js = fn + """
const mk=(og,id)=>({og,rowKey:id});
const a=[mk(0,"a"),mk(1,"b"),mk(1,"c"),mk(1,"d"),mk(1,"e"),mk(0,"f"),mk(1,"g"),mk(1,"h")];
groupRuns(a);
console.log(JSON.stringify(a.map(x=>[x.gid||"",!!x.ghide,x.gn||0])));
"""
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True).stdout.strip()
    assert out == '[["",false,0],["gb",true,0],["gb",true,0],["gb",true,0],["gb",false,3],["",false,0],["",false,0],["",false,0]]'
