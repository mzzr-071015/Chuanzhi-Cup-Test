"""A 包提交闸门（12-08 修改意见 v2 §3）。在包根目录下运行：python <path>/check_A_gate.py

与意见原文一致，唯一改动是第 4 组的一条断言：
  `mapped == 48` → `mapped >= 48`
原因：B 的原始运行记录里确实存在 3 份与 A 侧 app_version 全等的 fixed 记录
（`fixed-F-MEM-01-grounded` / `fixed-F-RET-02` / `fixed-F-RET-02-b`），只是 `config` 标签写成 `clean`。
按「有真证据就不用空值」填了这 3 行的 `b_run_id`，因此实际是 51/51 对位；
同时保留「未对位必须有 note」的检查，防止以后有人把对不上的行直接留空。
"""
import csv, glob, hashlib, json, os, re, subprocess, sys

import tempfile
_TMP_RECHECK = tempfile.mkdtemp(prefix="gate_recheck_")
FAIL = []
def ck(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (f"  | {detail}" if detail else ""))
    if not cond: FAIL.append(name)

# 1 基线口径
m = json.load(open("03_代码/output/metrics/metrics_summary.json", encoding="utf-8"))
bc = m["baseline_compare"]
ck("基线 ρ(JDI)=-0.1316", abs(bc["jdi_spearman"]["spearman"] + 0.1316) < 1e-9, bc["jdi_spearman"])
ck("基线 ρ(基线)=-0.0748", abs(bc["baseline_spearman"]["spearman"] + 0.0748) < 1e-9, bc["baseline_spearman"])
ck("winner=无", bc["winner_by_abs_rho"] == "无", bc["winner_by_abs_rho"])
ck("provenance 正式", m["_provenance"]["is_official"] is True and m["_provenance"]["cache_miss"] == 0)

# 2 纯误报改为 1/332
PF = "03_代码/output/metrics_postfix_91/post_fix_summary.json"
pf = json.load(open(PF, encoding="utf-8")) if os.path.exists(PF) else {"classification": {}}
c = pf["classification"]
ck("纯误报=1", c.get("pure_false_positive") == 1, c)
ck("56 轮合计", sum(c[k] for k in ("natural_node_failure", "generation_failure", "pure_false_positive")) == 56, c)
ck("修复表写 1/332", "1/332" in open("02_交付物/修复前后对照表.md", encoding="utf-8").read())

# 3 批次标签
txt = open("02_交付物/修复前后对照表.md", encoding="utf-8").read() + open("00_打包说明.md", encoding="utf-8").read()
ck("无「主批 fixed-r4」误标", "主批 `dify-1.19.0/fixed-r4`" not in txt)
ck("有改前/改后批次说明", "改前批次" in txt and "改后批次" in txt)
import collections
c1 = {json.load(open(p, encoding="utf-8"))["app_version"] for p in glob.glob("03_代码/data/runs/*/*.json")}
c2 = {json.load(open(p, encoding="utf-8"))["app_version"] for p in glob.glob("03_代码/data/runs_postfix_main/*/*.json")}
ck("data/runs 无 fixed-r4", "dify-1.19.0/fixed-r4" not in c1, c1)
ck("postfix 全 fixed-r4", c2 == {"dify-1.19.0/fixed-r4"}, c2)

# 4 映射表
MAP = "05_AB交流_外发件/51份运行映射表.csv"
if os.path.exists(MAP):
    mp = list(csv.DictReader(open(MAP, encoding="utf-8-sig")))
    ck("映射表 51 行", len(mp) == 51, len(mp))
    # 原文要求 ==48（认为 3 份 fixed 无 B 侧记录）；实测 B 原始记录有同版本 fixed，故改 >=48，
    # 且未对位的行必须写 note。
    mapped = sum(1 for x in mp if x["b_run_id"])
    explained = sum(1 for x in mp if not x["b_run_id"] and x["note"])
    ck("48 行以上对到 B（未对位须有 note）", mapped >= 48 and mapped + explained == len(mp),
       f"mapped={mapped} explained={explained}")
    ck("3 行 fixed 有 note 或已对位",
       sum(1 for x in mp if x["a_condition"] == "fixed" and (x["note"] or x["b_run_id"])) == 3)
else:
    ck("映射表已生成", False, MAP + " 不存在")

# 5 副本同步
same = diff = 0
for f in os.listdir("02_交付物"):
    p2 = os.path.join("03_代码/交付物", f)
    if os.path.exists(p2):
        a = open(os.path.join("02_交付物", f), "rb").read()
        b = open(p2, "rb").read()
        same += (a == b); diff += (a != b)
ck("两目录逐字节一致", diff == 0 and same >= 34, f"same={same} diff={diff}")

# 6 网页
s = open("03_代码/web/assets/data.js", encoding="utf-8").read()
d = json.loads(s[s.index("{"):].rstrip().rstrip(";"))
ck("网页 winner=无", d["meta"]["baseline_compare"]["winner_by_abs_rho"] == "无")
ck("网页 51 会话", len(d["conversations"]) == 51)
ck("网页无外链", "http://" not in s and "https://" not in s)


# 7 清单与哈希
mani = {}
for ln in open("MANIFEST.txt", encoding="utf-8"):
    q = ln.rstrip("\n")
    if q.startswith("传智杯国赛-A/"):
        p = q.rsplit("  ", 2)
        if len(p) == 3: mani[p[0]] = (p[1], p[2])
SKIP_DIR = {".pytest_cache", "__pycache__", ".git", ".idea"}
SKIP_FILE = {"MANIFEST.txt", "check_A_gate.py", "_gate_test.py", ".gitignore"}
disk = set()
for r, ds, fs in os.walk("."):
    ds[:] = [d for d in ds if d not in SKIP_DIR]
    for f in fs:
        if f in SKIP_FILE:
            continue
        disk.add("传智杯国赛-A/" + os.path.join(r, f).replace(".\\", "").replace("./", "").replace("\\", "/"))
# 12-09 v2：跑完 T1（真跑取证）后，output/case_gen/ 会新增一批运行产物，
# 截图会新增 png，此时条目数必然不等。判据改成「不多不少或只多在这两类允许目录」：
# 多出的文件若全在运行产物/截图目录内，算 PASS 但提示重出 MANIFEST；其余任何多/缺都算 FAIL。
ALLOW_EXTRA = ("传智杯国赛-A/03_代码/output/", "传智杯国赛-A/06_开源准备/截图/")
_extra = sorted(disk - set(mani))
_miss = sorted(set(mani) - disk)
_bad_extra = [x for x in _extra if not x.startswith(ALLOW_EXTRA)]
if len(mani) == len(disk):
    _note = f"{len(mani)} vs {len(disk)}"
elif not _miss and not _bad_extra:
    _note = f"{len(mani)} vs {len(disk)}；多出 {len(_extra)} 个均在运行产物/截图目录，提交前重出 MANIFEST 即入清单"
else:
    _note = f"{len(mani)} vs {len(disk)}；缺 {len(_miss)} 个、越界多出 {len(_bad_extra)} 个：{( _miss + _bad_extra)[:3]}"
ck("清单条目=文件数", len(mani) == len(disk) or (not _miss and not _bad_extra), _note[:200])
bad = []
for k, (sz, h12) in list(mani.items())[:10]:
    fp = k.replace("传智杯国赛-A/", "")
    if os.path.exists(fp):
        if hashlib.sha256(open(fp, "rb").read()).hexdigest()[:12] != h12: bad.append(k)
ck("前 10 哈希命中", not bad, bad)

# 8 合规与残留
# 12-09 修正记录（两次）：
#  ① 原来把含 {0,3} 的模式直接放进 argv，Git Bash/MSYS 会把 `{0,3}` 篡改成 `.3`，
#     grep 把模式当文件名、rc=2 退出，stdout 为空 -> 恒 PASS（假绿）；
#  ② 改用 `grep -f 模式文件` 后，在装了 Git Bash 的机器上正常，但在**没装 grep 的 Windows**
#     上直接抛 FileNotFoundError（[WinError 2] 系统找不到指定的文件），闸门崩在半路。
#     根因是「脚本依赖外部命令」本身不可靠。最终改为**纯 Python 扫描**，零外部依赖。
_PATH_PAT = re.compile(r"[A-Za-z]:.{0,3}[Uu]sers|（无密码）|Administrator")
hit = []
for r, ds, fs in os.walk("."):
    ds[:] = [d for d in ds if d not in SKIP_DIR]
    for f in fs:
        if f in SKIP_FILE:
            continue
        fp = os.path.join(r, f)
        try:
            with open(fp, encoding="utf-8", errors="ignore") as fh:
                for ln, line in enumerate(fh, 1):
                    if _PATH_PAT.search(line):
                        hit.append(f"{fp}:{ln}")
                        break
        except OSError:
            pass
ck("无本机路径", not hit,
   (", ".join(hit[:3]) + (f" … 共 {len(hit)} 处" if len(hit) > 3 else ""))[:160])
for w in ("5536", "667 行", "略胜"):
    ck(f"无残留「{w}」", w not in txt)
try:
    import pytest as _pytest  # noqa: F401
    _has_pytest = True
except Exception:
    _has_pytest = False
if _has_pytest:
    pt = subprocess.run([sys.executable, "-m", "pytest", "tests/", "-q"], cwd="03_代码",
                        capture_output=True, text=True)
    ck("pytest 90 passed", "90 passed" in pt.stdout and "failed" not in pt.stdout,
       (pt.stdout or pt.stderr).strip().splitlines()[-1][:80])
else:
    print("SKIP  pytest 90 passed  | 当前解释器没装依赖，先 python -m pip install -r 03_代码/requirements.txt 再复跑本条")

# 9 B 最终交付（2026-12-07）接入：台账 / 56 轮归因 / 分母 / 规模 / 9 条
ck("56 轮=50/5/1（B 逐轮归因）",
   c == {"natural_node_failure": 50, "generation_failure": 5, "pure_false_positive": 1}, c)
ck("A 侧原值保留 56/0/0",
   pf.get("classification_a_side") == {"natural_node_failure": 56, "generation_failure": 0,
                                       "pure_false_positive": 0}, pf.get("classification_a_side"))
ck("56 轮逐轮明细齐", len(pf.get("per_turn") or []) == 56, len(pf.get("per_turn") or []))
MAP2 = "05_AB交流_外发件/51份运行映射表_改后批次.csv"
if os.path.exists(MAP2):
    m2 = list(csv.DictReader(open(MAP2, encoding="utf-8-sig")))
    ck("改后批次映射 51 行", len(m2) == 51, len(m2))
    ck("改后批次 51/51 带 workflow run id",
       sum(1 for x in m2 if x["b_first_workflow_run_id"]) == 51,
       sum(1 for x in m2 if x["b_first_workflow_run_id"]))
else:
    ck("改后批次映射表已生成", False, MAP2 + " 不存在")
t_cross = open("02_交付物/跨业务对照表.md", encoding="utf-8").read()
ck("第二助手 54/128 标保守上界", "保守上界" in t_cross)
ck("91 份标 88 份/728 轮", "728" in open("02_交付物/修复前后对照表.md", encoding="utf-8").read())
t_val = open("02_交付物/效度表.md", encoding="utf-8").read()
ck("9 条 8/9 已写 + F-15 待裁", "8/9" in t_val and "待裁" in t_val)
ck("分母口径已写死", "两个分母别混" in open("02_交付物/检测器自检_三指标表.md", encoding="utf-8").read())

# 10 本轮（12-08）更正：根因、撤回与规模
t_cross = open("02_交付物/跨业务对照表.md", encoding="utf-8").read()
ck("9 份根因写成靶子契约缺陷", "靶子契约缺陷" in t_cross and "不是运维事故" in t_cross
   and "属**运维事故**" not in t_cross)
ck("三层注入只声称规则级", "注入 run 本体未产出" in t_cross)
t_04 = open("04_问题与解决记录.md", encoding="utf-8").read()
ck("18/24→24/24 已撤回", "18/24" in t_04 and "也撤回" in t_04)
ck("402 不再是当前卡点", "402，属外部卡点" not in t_04 and "402，属外部卡点" not in open("00_打包说明.md", encoding="utf-8").read())
t_fix = open("02_交付物/修复前后对照表.md", encoding="utf-8").read()
ck("r5 规模写明 88 份/308 轮", "88 份" in t_fix and "308 轮" in t_fix, "")
ck("mem4 仍不声称", "不代表 mem4 的效果" in t_fix)
ck("闸门随包、清单排除自身", os.path.exists("check_A_gate.py")
   and "check_A_gate.py" not in open("MANIFEST.txt", encoding="utf-8").read())

# 11 r5 批次归因：复算工具必须能复现主批 24/24，并给出 r5 的 30/48
import subprocess as _sp
_rr = _sp.run([sys.executable, "03_代码/tools/recheck_attribution.py", "--runs", "03_代码/data/runs",
               "--scenarios", "03_代码/data/scenarios", "--kb", "03_代码/config/knowledge_base.json",
               "--config", "03_代码/config/config.yaml", "--out", _TMP_RECHECK],
              capture_output=True, text=True, cwd=".")
ck("归因复算工具在主批复现 24/24", "24/24" in (_rr.stdout or ""), (_rr.stdout or _rr.stderr).strip()[-80:])
_r5 = "03_代码/output/metrics_r5_attrib_recheck/attribution_accuracy.json"
if os.path.exists(_r5):
    d5 = json.load(open(_r5, encoding="utf-8"))
    ck("r5 归因复算=30/48", d5["overall"]["numerator"] == 30 and d5["overall"]["denominator"] == 48, d5["overall"])
    ck("r5 跨层=18", d5.get("cross_layer_mismatch") == 18, d5.get("cross_layer_mismatch"))
else:
    ck("r5 归因证据已落盘", False, _r5 + " 不存在")
_t04 = open("04_问题与解决记录.md", encoding="utf-8").read()
ck("P-47 口径错配已写清", "P-47" in _t04 and "62.5" in _t04)

print("\n" + ("ALL PASS" if not FAIL else f"{len(FAIL)} FAIL: {FAIL}"))
sys.exit(0 if not FAIL else 1)
