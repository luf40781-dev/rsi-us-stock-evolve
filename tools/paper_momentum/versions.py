"""动量线宪法版本：找最新 v2.x 文件、每周一锁定一次、解析现役工具（只读宪法文件，绝不修改）。"""
import os, re, glob, hashlib, datetime as dt
ROOT = "."
CONST_DIR = f'{ROOT}/constitution'
PAT = re.compile(r'^动量线宪法 v(\d+(?:\.\d+)*)\.md$')
# 代码里已经实现的工具（只有在训练段/验证段测过、写进“现役工具”的才会进这里）
CODED = {'T1': 'Kell 回踩 + Ritchie 0.5% 风险定仓', 'T2': '12-1 动量 + 1.25% 风险预算 + 40% 策略红线',
         'T3': 'e2 趋势模板突破', 'T4': '多空趋势叠加（ETF 版，静态 70/30 备用形态）', 'T5': '整条线 20%/30% 回撤刹车',
         'T6': '熊后/V 反转（C1）：T2 停开新仓，T2 空闲资金进 VTWO（代 IWM）'}
# 代码写好后从哪一周的锁定开始生效（ISO 周，周一锁定）。没写的工具 = 一直有效。
# 规矩：新代码只从下一次每周锁定起生效，本周已锁定的版本照旧。T6 代码 2026-11-22 写成，W48（11/23 那周）仍只交易 T1–T5。
CODED_FROM = {'T6': '2026-W49'}

def coded_for_week(wk):
    return [t for t in CODED if CODED_FROM.get(t, '') <= wk]

def sha256(p):
    return hashlib.sha256(open(p, 'rb').read()).hexdigest()

def list_versions():
    out = []
    for p in glob.glob(f'{CONST_DIR}/*.md'):
        m = PAT.match(os.path.basename(p))
        if m:
            v = tuple(int(x) for x in m.group(1).split('.'))
            if v[0] >= 2:
                out.append((v, 'v' + m.group(1), p))
    return sorted(out)

def newest():
    vs = list_versions()
    if not vs:
        raise SystemExit('constitution/ 里找不到 “动量线宪法 v2*.md”')
    v, name, p = vs[-1]
    return dict(version=name, file=p, sha256=sha256(p))

def parse_tools(path):
    """只读第 4 节“现役工具”里的 ### Tn 标题；观察库、测过不用的工具都不读。标题含“停用/淘汰”的算不现役。"""
    txt = open(path, encoding='utf-8').read().split('\n')
    active, inactive, in4 = [], [], False
    for line in txt:
        if line.startswith('## '):
            in4 = bool(re.match(r'^## *4[.．、 ]', line)) or ('现役工具' in line)
            continue
        if in4:
            m = re.match(r'^### *(T\d+)\b(.*)$', line)
            if m:
                (inactive if re.search('停用|淘汰|暂停', m.group(2)) else active).append(m.group(1))
    return active, inactive

def iso_week(d=None):
    d = d or dt.date.today()
    y, w, _ = d.isocalendar()
    return f'{y}-W{w:02d}'

def resolve(state, persist_ok, today=None):
    """每周换一次版本：本周第一次运行（正常是周一早上）锁定最新版本；周二到周五沿用本周锁定的版本。
    返回 (lock, notes)。persist_ok=False（离线 dry-run）时不改 state。"""
    today = today or dt.date.today()
    wk = iso_week(today)
    lock = state.get('version_lock')
    notes = []
    if not lock or lock.get('week') != wk:
        nv = newest()
        lock = dict(week=wk, version=nv['version'], file=nv['file'], sha256=nv['sha256'], locked_on=str(today), coded=coded_for_week(wk))
        notes.append(f"本周（{wk}）锁定宪法 {nv['version']}（sha256 {nv['sha256'][:12]}…）")
        if persist_ok:
            state['version_lock'] = lock
    else:
        nv = newest()
        if nv['version'] != lock['version']:
            notes.append(f"宪法已有新版本 {nv['version']}，按规矩下周一开盘前才换；本周继续用 {lock['version']}")
    if os.path.exists(lock['file']):
        cur = sha256(lock['file'])
        if cur != lock['sha256']:
            notes.append(f"⚠️ 本周锁定的 {lock['version']} 文件内容在周中被改过（sha256 变了）；交易仍按锁定时的工具清单，下周一重新锁定")
    active, inactive = parse_tools(lock['file']) if os.path.exists(lock['file']) else (list(CODED), [])
    if not lock.get('tools'):
        lock['tools'] = active
    tools = lock['tools']
    coded = lock.get('coded')
    if coded is None:                         # 旧格式的锁（没记 coded）：按锁定那一周算，结果和当时一样
        coded = coded_for_week(lock.get('week', wk))
    live = [t for t in tools if t in coded]
    uncoded = [t for t in tools if t not in coded]
    later = [t for t in uncoded if t in CODED]
    never = [t for t in uncoded if t not in CODED]
    if never:
        notes.append(f"版本 {lock['version']} 的工具 {never} 还没写成代码（tools not yet coded），先只交易已实现的 {live}")
    if later:
        notes.append(f"工具 {later} 的代码已写好，但按规矩从 {', '.join(sorted({CODED_FROM[t] for t in later}))} 那周的周一锁定起才生效；本周（{lock['week']}）只交易 {live}")
    return lock, live, uncoded, notes

def week_monday(wk):
    y, w = wk.split('-W'); return dt.date.fromisocalendar(int(y), int(w), 1)
