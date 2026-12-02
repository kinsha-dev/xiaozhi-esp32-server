import re
import subprocess
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "ctrl_ui" / "index.html").read_text()


def test_threads_fold_behind_a_toggle():
    assert "function groupRuns(" in HTML and "earlier messages" in HTML and ".ghide:not(.pinned)" in HTML
    assert "b.fk=foldKey(r,b)" in HTML


def run_groups(items):
    start = HTML.index("const isAnswer")
    end = HTML.index("const CLAMPED=")
    js = HTML[start:end] + f"\nconst a={items};groupTasks(a);groupRuns(a);console.log(JSON.stringify(a.map(x=>[x.gid||'',!!x.ghide,x.gn||0])));"
    return subprocess.run(["node", "-e", js], capture_output=True, text=True).stdout.strip()


def test_close_messages_of_one_agent_fold_and_the_newest_stays_open():
    items = ("[{fk:'c',t:100,rowKey:'a',text:'x'},{fk:'c',t:160,rowKey:'b',text:'y'},{fk:'g',t:170,rowKey:'g1',text:'z'},"
             "{fk:'c',t:220,rowKey:'d',text:'w'}]")
    assert run_groups(items) == '[["ga",true,0],["ga",true,0],["",false,0],["ga",false,2]]'


def test_fuzzy_a_longer_gap_joins_only_with_similar_wording():
    similar = ("[{fk:'c',t:1000,rowKey:'a',text:'tunnel cloudflare fixed link'},{fk:'c',t:1100,rowKey:'b',text:'cloudflare tunnel works'},"
               "{fk:'c',t:3500,rowKey:'c',text:'the tunnel link cloudflare again'}]")
    other = ("[{fk:'c',t:1000,rowKey:'a',text:'tunnel cloudflare fixed link'},{fk:'c',t:1100,rowKey:'b',text:'cloudflare tunnel works'},"
             "{fk:'c',t:3500,rowKey:'c',text:'pizza dinner tonight maybe'}]")
    assert run_groups(similar) == '[["ga",true,0],["ga",true,0],["ga",false,2]]'
    assert run_groups(other) == '[["",false,0],["",false,0],["",false,0]]'


def test_nothing_folds_across_a_long_gap_or_below_three():
    assert run_groups("[{fk:'c',t:1000,rowKey:'a',text:'x'},{fk:'c',t:99999,rowKey:'b',text:'x'},{fk:'c',t:199999,rowKey:'c',text:'x'}]") == \
        '[["",false,0],["",false,0],["",false,0]]'
    assert run_groups("[{fk:'c',t:1000,rowKey:'a',text:'x'},{fk:'c',t:1010,rowKey:'b',text:'x'}]") == '[["",false,0],["",false,0]]'


def test_notifications_get_a_reply_that_defaults_to_claude():
    assert 'r.type=="notifications"||/^Notifications/.test(r.source||"")' in HTML
    start = HTML.index("const REPLY_FROM")
    end = HTML.index("\n", HTML.index("const replyTarget"))
    js = ("const CHAT_TO={Claude:'claude'};" + HTML[start:end] +
          "\nconsole.log(JSON.stringify(replyTarget({id:7,type:'notifications',source:'Notifications · Phone',direction:'to',time:'t'},'hello')))")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True).stdout.strip()
    assert '"to":"claude"' in out and '"who":"Notifications · Phone"' in out and '"quote":"hello"' in out


def test_threads_are_limited_by_gap_and_total_span():
    assert "near=600,far=2700,span=7200" in HTML and "b.t-g.t0<=span" in HTML
    items = "[{fk:'c',t:1000,rowKey:'a',text:'x'},{fk:'c',t:1500,rowKey:'b',text:'x'},{fk:'c',t:2000,rowKey:'c',text:'x'}," \
            "{fk:'c',t:8500,rowKey:'d',text:'x'},{fk:'c',t:9000,rowKey:'e',text:'x'},{fk:'c',t:9500,rowKey:'f',text:'x'}]"
    assert run_groups(items) == '[["ga",true,0],["ga",true,0],["ga",false,2],["gd",true,0],["gd",true,0],["gd",false,2]]'


def test_floating_jump_to_latest_button():
    assert 'jump.id="jump"' in HTML and "Latest" in HTML and "#jump{position:absolute" in HTML


def test_task_answers_fold_under_the_command():
    items = ("[{command:1,variant:'me',t:1000,rowKey:'c'},{variant:'thread',t:1000,rowKey:'t1'},{variant:'actions',agent:'actions',t:1005,rowKey:'a1'},"
             "{agent:'vibi',variant:'other',t:1010,rowKey:'s',text:'Started'},{agent:'claude',variant:'other',t:1020,rowKey:'x',text:'other'},"
             "{agent:'vibi',variant:'other',t:1100,rowKey:'f',text:'Task finished'}]")
    out = run_groups(items)
    assert out == '[["",false,0],["tc",true,0],["tc",true,0],["tc",true,0],["",false,0],["tc",false,3]]'


def test_a_late_answer_or_a_new_command_ends_the_task_thread():
    items = ("[{command:1,variant:'me',t:1000,rowKey:'c'},{agent:'vibi',variant:'other',t:1010,rowKey:'a',text:'one'},"
             "{agent:'vibi',variant:'other',t:1020,rowKey:'b',text:'two'},{command:1,variant:'me',t:1030,rowKey:'d'},"
             "{agent:'vibi',variant:'other',t:1040,rowKey:'e',text:'three'}]")
    assert run_groups(items) == '[["",false,0],["tc",true,0],["tc",false,1],["",false,0],["",false,0]]'
    late = "[{command:1,variant:'me',t:1000,rowKey:'c'},{agent:'vibi',variant:'other',t:1010,rowKey:'a',text:'one'},{agent:'vibi',variant:'other',t:5000,rowKey:'b',text:'two'}]"
    assert run_groups(late) == '[["",false,0],["",false,0],["",false,0]]'
